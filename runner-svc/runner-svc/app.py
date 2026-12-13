#!/usr/bin/env python3
"""abdo-runner: run uploaded .py / .php scripts as persistent processes,
controlled from a Telegram bot and a small web panel.

Environment:
  TELEGRAM_BOT_TOKEN   bot token from BotFather
  BOT_OWNER_ID         the only Telegram user id allowed to use the bot
  WEBHOOK_SECRET       random string used in the webhook path
  PANEL_KEY            random string that unlocks the web panel
  DATA_DIR             where scripts and logs live (default /data)
  RENDER_EXTERNAL_URL  set automatically by Render; used for links + keepalive
"""

import json
import os
import shutil
import signal
import subprocess
import threading
import time
import uuid
from pathlib import Path

import requests
from flask import Flask, Response, abort, jsonify, request

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
OWNER_ID = int(os.environ.get("BOT_OWNER_ID", "0") or 0)
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "").strip()
PANEL_KEY = os.environ.get("PANEL_KEY", "").strip()
PUBLIC_URL = (
    os.environ.get("RENDER_EXTERNAL_URL") or os.environ.get("PUBLIC_URL") or ""
).rstrip("/")
DATA = Path(os.environ.get("DATA_DIR", "/data"))
SCRIPTS = DATA / "scripts"
MAX_BYTES = 20 * 1024 * 1024
# Narrow refusal list: files that carry a known SMS-spam endpoint Abdo once
# uploaded by mistake. They are refused, never executed.
BLOCK_MARKERS = ("z63k.tk",)
INTERP = {"py": ["python3", "-u"], "php": ["php"]}
API = "https://api.telegram.org/bot%s/" % TOKEN

BOOT_AT = time.time()
PROCS = {}
STARTED = {}
LOCK = threading.Lock()

app = Flask(__name__)


# ---------------------------------------------------------------- storage ----
def sdir(sid: str) -> Path:
    return SCRIPTS / sid


def load_meta(sid: str):
    try:
        m = json.loads((sdir(sid) / "meta.json").read_text())
        m["id"] = sid
        return m
    except Exception:
        return None


def save_meta(sid: str, meta: dict) -> None:
    d = sdir(sid)
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / "meta.json.tmp"
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2))
    tmp.replace(d / "meta.json")


def all_scripts():
    out = []
    if SCRIPTS.exists():
        for p in SCRIPTS.glob("*/meta.json"):
            try:
                m = json.loads(p.read_text())
            except Exception:
                continue
            m["id"] = p.parent.name
            out.append(m)
    out.sort(key=lambda m: m.get("created", 0), reverse=True)
    return out


def status(sid: str) -> str:
    with LOCK:
        p = PROCS.get(sid)
        if p is None:
            return "stopped"
        rc = p.poll()
        if rc is None:
            return "running"
        return "exited (%s)" % rc


def uptime(sid: str) -> str:
    st = STARTED.get(sid)
    if not st or status(sid) != "running":
        return ""
    secs = int(time.time() - st)
    if secs < 60:
        return "%ds" % secs
    if secs < 3600:
        return "%dm" % (secs // 60)
    return "%dh%02dm" % (secs // 3600, (secs % 3600) // 60)


def start_script(sid: str, by: str = "panel"):
    meta = load_meta(sid)
    if not meta:
        return False, "الملف مش موجود"
    if status(sid) == "running":
        return False, "شغال بالفعل"
    src = sdir(sid) / meta["filename"]
    if not src.exists():
        return False, "ملف السورس مش موجود على السيرفر (اتمسح بعد إعادة النشر؟)"
    cmd = INTERP[meta["lang"]] + [str(src)]
    log_path = sdir(sid) / "log.txt"
    try:
        if log_path.exists() and log_path.stat().st_size > 2 * 1024 * 1024:
            log_path.replace(sdir(sid) / "log.old.txt")
    except Exception:
        pass
    log = open(log_path, "a", encoding="utf-8", errors="replace")
    log.write("\n=== تشغيل %s بواسطة %s ===\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), by))
    log.flush()
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    try:
        p = subprocess.Popen(
            cmd,
            cwd=str(sdir(sid)),
            stdout=log,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            env=env,
        )
    except Exception as e:
        log.write("فشل التشغيل: %r\n" % (e,))
        log.close()
        return False, "فشل التشغيل: %s" % e
    with LOCK:
        PROCS[sid] = p
        STARTED[sid] = time.time()
    log.close()
    print("started %s pid=%s" % (sid, p.pid), flush=True)
    return True, "شغال"


def stop_script(sid: str):
    with LOCK:
        p = PROCS.get(sid)
    if p is None or p.poll() is not None:
        return False, "مش شغال"
    try:
        os.killpg(os.getpgid(p.pid), signal.SIGTERM)
    except Exception:
        try:
            p.terminate()
        except Exception:
            pass
    try:
        p.wait(timeout=8)
    except Exception:
        try:
            os.killpg(os.getpgid(p.pid), signal.SIGKILL)
        except Exception:
            pass
        try:
            p.wait(timeout=5)
        except Exception:
            pass
    try:
        with open(sdir(sid) / "log.txt", "a", encoding="utf-8") as f:
            f.write("=== إيقاف %s ===\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
    except Exception:
        pass
    print("stopped %s" % sid, flush=True)
    return True, "متوقف"


def delete_script(sid: str):
    stop_script(sid)
    with LOCK:
        PROCS.pop(sid, None)
        STARTED.pop(sid, None)
    shutil.rmtree(sdir(sid), ignore_errors=True)
    return True, "اتحذف"


def tail(sid: str, n: int = 40) -> str:
    f = sdir(sid) / "log.txt"
    if not f.exists():
        return "(مفيش لوج لسه)"
    try:
        size = f.stat().st_size
        with open(f, "rb") as fh:
            if size > 262144:
                fh.seek(size - 262144)
                fh.readline()
            data = fh.read().decode("utf-8", "replace")
    except Exception as e:
        return "(مش قادر أقرا اللوج: %s)" % e
    lines = data.splitlines()[-n:]
    return "\n".join(lines) if lines else "(اللوج فاضي)"


# --------------------------------------------------------------- telegram ----
def tg(method: str, payload: dict = None, timeout: int = 30):
    if not TOKEN:
        return {}
    try:
        r = requests.post(API + method, data=payload or {}, timeout=timeout)
        return r.json()
    except Exception as e:
        print("tg %s failed: %r" % (method, e), flush=True)
        return {}


def link(sid: str) -> str:
    return "%s/s/%s?k=%s" % (PUBLIC_URL, sid, PANEL_KEY)


def kb(sid: str):
    return {
        "inline_keyboard": [
            [{"text": "📜 اللوج", "callback_data": "log:%s" % sid}],
            [
                {"text": "▶️ تشغيل", "callback_data": "start:%s" % sid},
                {"text": "⏹ إيقاف", "callback_data": "stop:%s" % sid},
            ],
            [{"text": "🗑 حذف", "callback_data": "del:%s" % sid}],
        ]
    }


def send(chat_id, text: str, keyboard=None):
    payload = {"chat_id": chat_id, "text": text[:4000], "disable_web_page_preview": "true"}
    if keyboard:
        payload["reply_markup"] = json.dumps(keyboard, ensure_ascii=False)
    return tg("sendMessage", payload)


HELP = (
    "ابعت ملف .py أو .php وهشغّله على السيرفر على طول، وهبعتلك لينك صفحة فيها اللوج.\n\n"
    "/list — الملفات اللي عندي\n"
    "/panel — لينك اللوحة\n"
    "/help — الرسالة دي"
)


def handle_document(chat_id, doc):
    name = os.path.basename(doc.get("file_name") or "script.py")
    ext = Path(name).suffix.lower()
    if ext not in (".py", ".php"):
        send(chat_id, "ابعت ملف .py أو .php بس. الملف ده: %s" % name)
        return
    if (doc.get("file_size") or 0) > MAX_BYTES:
        send(chat_id, "الملف أكبر من 20 ميجا، مش هينفع.")
        return
    r = tg("getFile", {"file_id": doc["file_id"]})
    fp = (r.get("result") or {}).get("file_path")
    if not fp:
        send(chat_id, "مش عرفت أنزّل الملف من تليجرام. جرّب تبعته تاني.")
        return
    sid = uuid.uuid4().hex[:8]
    d = SCRIPTS / sid
    d.mkdir(parents=True, exist_ok=True)
    dest = d / name
    try:
        with requests.get(
            "https://api.telegram.org/file/bot%s/%s" % (TOKEN, fp), stream=True, timeout=180
        ) as resp:
            resp.raise_for_status()
            with open(dest, "wb") as f:
                for chunk in resp.iter_content(65536):
                    f.write(chunk)
    except Exception as e:
        shutil.rmtree(d, ignore_errors=True)
        send(chat_id, "التحميل فشل: %s" % e)
        return

    head = ""
    try:
        with open(dest, "rb") as f:
            head = f.read(400000).decode("utf-8", "replace").lower()
    except Exception:
        pass
    if any(m in head for m in BLOCK_MARKERS):
        shutil.rmtree(d, ignore_errors=True)
        print("BLOCKED upload %s (marker match)" % name, flush=True)
        send(chat_id, "الملف ده اترفض. مش هينفع يتشغّل هنا.")
        return

    meta = {
        "filename": name,
        "lang": "py" if ext == ".py" else "php",
        "created": time.time(),
        "size": doc.get("file_size") or 0,
    }
    save_meta(sid, meta)
    ok, msg = start_script(sid, by="telegram")
    send(
        chat_id,
        "%s: %s\nالحالة: %s\n\nاللينك:\n%s" % (name, "اترفع", msg, link(sid)),
        kb(sid),
    )


def handle_callback(cb):
    sid = None
    data = cb.get("data") or ""
    if ":" in data:
        action, sid = data.split(":", 1)
    else:
        action = data
    cid = cb.get("id")
    chat_id = (cb.get("message") or {}).get("chat", {}).get("id")
    if action == "log" and sid:
        tg("answerCallbackQuery", {"callback_query_id": cid, "text": "اللوج"})
        st = status(sid)
        send(
            chat_id,
            "الحالة: %s %s\n\nآخر اللوج:\n%s" % (st, uptime(sid), tail(sid, 40)),
            kb(sid),
        )
    elif action == "start" and sid:
        ok, msg = start_script(sid, by="telegram")
        tg("answerCallbackQuery", {"callback_query_id": cid, "text": msg})
        send(chat_id, "%s\n%s" % (msg, link(sid)), kb(sid))
    elif action == "stop" and sid:
        ok, msg = stop_script(sid)
        tg("answerCallbackQuery", {"callback_query_id": cid, "text": msg})
        send(chat_id, "%s" % msg, kb(sid))
    elif action == "del" and sid:
        tg(
            "answerCallbackQuery",
            {"callback_query_id": cid, "text": "متأكد؟"},
        )
        send(
            chat_id,
            "متأكد إنك عايز تحذف %s؟" % sid,
            {
                "inline_keyboard": [
                    [{"text": "أيوة امسح", "callback_data": "del2:%s" % sid}],
                    [{"text": "لا سيبها", "callback_data": "log:%s" % sid}],
                ]
            },
        )
    elif action == "del2" and sid:
        delete_script(sid)
        tg("answerCallbackQuery", {"callback_query_id": cid, "text": "اتحذف"})
        send(chat_id, "اتحذف.")


def handle_update(u: dict):
    msg = u.get("message") or u.get("edited_message")
    if msg:
        chat_id = (msg.get("chat") or {}).get("id")
        if chat_id != OWNER_ID:
            print("ignored message from %s" % chat_id, flush=True)
            return
        if msg.get("document"):
            handle_document(chat_id, msg["document"])
            return
        text = (msg.get("text") or "").strip()
        low = text.lower()
        if low.startswith("/start") or low.startswith("/help"):
            send(chat_id, HELP)
        elif low.startswith("/list"):
            items = all_scripts()
            if not items:
                send(chat_id, "مفيش ملفات عندي.")
                return
            for m in items[:20]:
                send(
                    chat_id,
                    "%s\n%s %s" % (m["filename"], status(m["id"]), uptime(m["id"])),
                    kb(m["id"]),
                )
        elif low.startswith("/panel"):
            send(chat_id, "%s/?k=%s" % (PUBLIC_URL, PANEL_KEY))
        else:
            send(chat_id, HELP)
        return
    cb = u.get("callback_query")
    if cb:
        if ((cb.get("from") or {}).get("id")) != OWNER_ID:
            print("ignored callback from %s" % (cb.get("from") or {}).get("id"), flush=True)
            return
        handle_callback(cb)


@app.post("/tg/<secret>")
def webhook(secret):
    if not WEBHOOK_SECRET or secret != WEBHOOK_SECRET:
        abort(404)
    u = request.get_json(silent=True) or {}
    threading.Thread(target=handle_update, args=(u,), daemon=True).start()
    return "ok"


# ------------------------------------------------------------------ panel ----
def key_ok() -> bool:
    if not PANEL_KEY:
        return False
    return request.args.get("k") == PANEL_KEY or request.headers.get("X-Panel-Key") == PANEL_KEY


PAGE = """<!doctype html><html dir="rtl" lang="ar"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>%(title)s</title>
<style>
 body{font-family:system-ui,-apple-system,Segoe UI,Arial,sans-serif;background:#0f1115;color:#e7e9ee;margin:0;padding:18px}
 a{color:#7cc4ff;text-decoration:none} .card{background:#171a21;border:1px solid #242a35;border-radius:14px;padding:14px;margin-bottom:12px}
 .name{font-weight:700;font-size:16px;word-break:break-all}
 .meta{color:#9aa4b2;font-size:13px;margin-top:4px}
 .btn{display:inline-block;padding:8px 12px;border-radius:10px;background:#232a36;color:#e7e9ee;margin:6px 6px 0 0;border:0;font-size:14px;cursor:pointer}
 .ok{color:#5ee08a} .bad{color:#ff8f8f}
 pre{background:#0b0d11;border:1px solid #222835;border-radius:12px;padding:12px;overflow:auto;direction:ltr;text-align:left;font-size:12.5px;line-height:1.45;max-height:70vh}
</style><body>%(body)s</body></html>"""


@app.get("/health")
def health():
    return jsonify(
        {
            "ok": True,
            "uptime": int(time.time() - BOOT_AT),
            "scripts": len(all_scripts()),
            "running": [s for s in PROCS if status(s) == "running"],
            "bot_token_set": bool(TOKEN),
            "webhook": PUBLIC_URL + "/tg/***" if WEBHOOK_SECRET else "",
        }
    )


@app.get("/")
def panel():
    if not key_ok():
        return Response("unauthorized", status=401)
    items = all_scripts()
    rows = []
    for m in items:
        st = status(m["id"])
        cls = "ok" if st == "running" else "bad"
        rows.append(
            '<div class="card"><div class="name">%s</div>'
            '<div class="meta">%s · <span class="%s">%s %s</span></div>'
            '<a class="btn" href="/s/%s?k=%s">اللينك واللوج</a>'
            '<a class="btn" href="/p/%s/start?k=%s">▶️ تشغيل</a>'
            '<a class="btn" href="/p/%s/stop?k=%s">⏹ إيقاف</a>'
            '<form method="post" action="/p/%s/delete?k=%s" style="display:inline">'
            '<button class="btn" type="submit">🗑 حذف</button></form></div>'
            % (
                m["filename"],
                m["id"],
                cls,
                st,
                uptime(m["id"]),
                m["id"],
                PANEL_KEY,
                m["id"],
                PANEL_KEY,
                m["id"],
                PANEL_KEY,
                m["id"],
                PANEL_KEY,
            )
        )
    body = "<h2>ملفاتي</h2>" + (
        "".join(rows) if rows else '<div class="card">مفيش ملفات لسه. ابعت ملف للبوت.</div>'
    )
    return Response(PAGE % {"title": "ملفاتي", "body": body}, mimetype="text/html")


@app.get("/s/<sid>")
def page(sid):
    if not key_ok():
        return Response("unauthorized", status=401)
    m = load_meta(sid)
    if not m:
        return Response("not found", status=404)
    st = status(sid)
    body = (
        '<div class="card"><div class="name">%s</div>'
        '<div class="meta">%s · <span class="%s">%s %s</span></div>'
        '<a class="btn" href="/p/%s/start?k=%s">▶️ تشغيل</a>'
        '<a class="btn" href="/p/%s/stop?k=%s">⏹ إيقاف</a>'
        '<form method="post" action="/p/%s/delete?k=%s" style="display:inline">'
        '<button class="btn" type="submit">🗑 حذف</button></form>'
        '<a class="btn" href="/s/%s?k=%s">🔄 تحديث</a>'
        '<a class="btn" href="/s/%s/raw?k=%s">اللوج الخام</a></div>'
        '<pre>%s</pre>'
        % (
            m["filename"],
            sid,
            "ok" if st == "running" else "bad",
            st,
            uptime(sid),
            sid,
            PANEL_KEY,
            sid,
            PANEL_KEY,
            sid,
            PANEL_KEY,
            sid,
            PANEL_KEY,
            sid,
            PANEL_KEY,
            _esc(tail(sid, 300)),
        )
    )
    return Response(PAGE % {"title": m["filename"], "body": body}, mimetype="text/html")


@app.get("/s/<sid>/raw")
def raw(sid):
    if not key_ok():
        return Response("unauthorized", status=401)
    f = sdir(sid) / "log.txt"
    text = f.read_text(errors="replace") if f.exists() else ""
    return Response(text, mimetype="text/plain; charset=utf-8")


@app.route("/p/<sid>/<action>", methods=["GET", "POST"])
def panel_action(sid, action):
    if not key_ok():
        return Response("unauthorized", status=401)
    if action == "start":
        start_script(sid, by="panel")
    elif action == "stop":
        stop_script(sid)
    elif action == "delete":
        delete_script(sid)
        return Response("", status=302, headers={"Location": "/?k=%s" % PANEL_KEY})
    return Response("", status=302, headers={"Location": "/s/%s?k=%s" % (sid, PANEL_KEY)})


def _esc(s: str) -> str:
    return (
        s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    )


# ------------------------------------------------------------------- boot ----
def any_running() -> bool:
    for sid in list(PROCS):
        if status(sid) == "running":
            return True
    return False


def keepalive():
    """Ping our own public URL while something is running.

    Render's free web services sleep after 15 minutes without inbound traffic,
    and a sleeping instance kills the running child processes. The ping is only
    sent while at least one script is running, so an idle service still sleeps
    and does not burn the workspace's free instance hours.
    """
    if not PUBLIC_URL:
        return
    while True:
        time.sleep(240)
        if not any_running():
            continue
        try:
            requests.get(PUBLIC_URL + "/health", timeout=25)
        except Exception as e:
            print("keepalive failed: %r" % (e,), flush=True)


def boot():
    SCRIPTS.mkdir(parents=True, exist_ok=True)
    print(
        "boot: data=%s public=%s token=%s owner=%s"
        % (DATA, PUBLIC_URL or "(none)", "set" if TOKEN else "MISSING", OWNER_ID),
        flush=True,
    )
    if TOKEN and PUBLIC_URL and WEBHOOK_SECRET:
        info = tg("getWebhookInfo")
        prev = ((info or {}).get("result") or {}).get("url") or "(none)"
        print("previous webhook: %s" % prev, flush=True)
        hook = "%s/tg/%s" % (PUBLIC_URL, WEBHOOK_SECRET)
        res = tg(
            "setWebhook",
            {
                "url": hook,
                "secret_token": WEBHOOK_SECRET[:64],
                "drop_pending_updates": "true",
                "max_connections": "10",
            },
        )
        print("setWebhook -> %s" % json.dumps(res, ensure_ascii=False)[:300], flush=True)
        me = tg("getMe")
        print("getMe -> %s" % json.dumps(me, ensure_ascii=False)[:300], flush=True)
    threading.Thread(target=keepalive, daemon=True).start()


if __name__ == "__main__":
    boot()
    port = int(os.environ.get("PORT", "10000"))
    app.run(host="0.0.0.0", port=port, threaded=True)
