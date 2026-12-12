"""بوت تليجرام لرفع وتشغيل سكربتات بايثون — التشغيل على خدمة Render (runner-exec).

البوت واجهة بس: بيرفع الملف لخدمة التنفيذ، وهي بتثبّت المكتبات الناقصة وقت الرفع،
وبتشغّل وتوقف وترجّع اللوج. التخزين والتنفيذ كله على Render عشان النت شغال هناك.

متغيّرات البيئة:
    EXEC_URL            رابط خدمة التنفيذ (إلزامي)
    EXEC_KEY            السر المشترك مع خدمة التنفيذ (إلزامي)
    TELEGRAM_BOT_TOKEN  توكن البوت
    BOT_OWNER_ID        آيدي تليجرام المسموح له
    BOT_WEBHOOK_SECRET  سر مسار الويبهوك
    PORT                افتراضي 7860
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request

from flask import Flask, abort, jsonify, request

EXEC_URL = os.environ.get("EXEC_URL", "").rstrip("/")
SITE_URL = os.environ.get("SITE_URL", "").rstrip("/")
SITE_PASSWORD = os.environ.get("SITE_PASSWORD", "")
EXEC_KEY = os.environ.get("EXEC_KEY", "")
TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
OWNER_ID = int(os.environ.get("BOT_OWNER_ID", "0") or 0)
WEBHOOK_SECRET = os.environ.get("BOT_WEBHOOK_SECRET", "")
API_BASE = os.environ.get("TELEGRAM_API_BASE", "https://api.telegram.org").rstrip("/")
LOG_CHUNK = 3500

app = Flask(__name__)


# ------------------------------------------------------------------ telegram
def tg(method: str, **payload) -> dict:
    url = f"{API_BASE}/bot{TOKEN}/{method}"
    data = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode())
        except Exception:  # noqa: BLE001
            return {"ok": False, "description": f"HTTP {exc.code}"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "description": f"{type(exc).__name__}: {exc}"}


def tg_send_document(chat_id: int, filename: str, data: bytes) -> dict:
    boundary = "----abdobotboundary"
    parts = []
    parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{chat_id}\r\n".encode())
    parts.append(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"{filename}\"\r\n"
        f"Content-Type: application/octet-stream\r\n\r\n".encode() + data + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode())
    body = b"".join(parts)
    req = urllib.request.Request(
        f"{API_BASE}/bot{TOKEN}/sendDocument", data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode() or "{}")
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "description": str(exc)}


def send(chat_id: int, text: str, keyboard: list | None = None) -> dict:
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
               "disable_web_page_preview": True}
    if keyboard:
        payload["reply_markup"] = {"inline_keyboard": keyboard}
    return tg("sendMessage", **payload)


def edit(chat_id: int, message_id: int, text: str, keyboard: list | None = None) -> dict:
    payload = {"chat_id": chat_id, "message_id": message_id, "text": text,
               "parse_mode": "HTML", "disable_web_page_preview": True}
    if keyboard:
        payload["reply_markup"] = {"inline_keyboard": keyboard}
    return tg("editMessageText", **payload)


def answer(cb_id: str, text: str = "") -> None:
    tg("answerCallbackQuery", callback_query_id=cb_id, text=text[:180])


# ------------------------------------------------------------------ executor
class Exec:
    """عميل خدمة التنفيذ على Render."""

    def __init__(self, base: str, key: str) -> None:
        self.base = base.rstrip("/")
        self.key = key

    def _call(self, method: str, path: str, payload: dict | None = None) -> dict:
        if not self.base:
            return {"ok": False, "error": "خدمة التنفيذ مش مضبوطة (EXEC_URL فاضي)"}
        url = f"{self.base}{path}"
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "X-Exec-Key": self.key, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                return json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as exc:
            try:
                return json.loads(exc.read().decode())
            except Exception:  # noqa: BLE001
                return {"ok": False, "error": f"خدمة التنفيذ رجّعت HTTP {exc.code}"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"مش قادر أوصل لخدمة التنفيذ: {type(exc).__name__}"}

    def health(self) -> dict:
        return self._call("GET", "/healthz")

    def upload(self, name: str, data: bytes) -> dict:
        import base64

        return self._call("POST", "/scripts", {"name": name,
                                               "source_b64": base64.b64encode(data).decode()})

    def scripts(self) -> dict:
        return self._call("GET", "/scripts")

    def run(self, sid: str) -> dict:
        return self._call("POST", f"/scripts/{sid}/run")

    def stop(self, sid: str) -> dict:
        return self._call("POST", f"/scripts/{sid}/stop")

    def log(self, sid: str, offset: int = 0) -> dict:
        return self._call("GET", f"/scripts/{sid}/log?offset={offset}")

    def delete(self, sid: str) -> dict:
        return self._call("DELETE", f"/scripts/{sid}")

    def source(self, sid: str) -> dict:
        return self._call("GET", f"/scripts/{sid}/source")


exec_service = Exec(EXEC_URL, EXEC_KEY)

STATE_LABEL = {"running": "🟢 شغال", "stopped": "⏹️ واقف", "finished": "✅ خلص",
               "idle": "⚪️ متوقف مؤقتًا"}


def esc(text: str) -> str:
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def scripts_text(limit: int = 8):
    res = exec_service.scripts()
    if not res.get("ok"):
        return ("مش قادر أجيب قائمة السكربتات.\n" + esc(res.get("error", "")),
                [[{"text": "🔄 تحديث", "callback_data": "list"}]])
    items = res.get("scripts") or []
    if not items:
        return ("مفيش سكربتات لسه.\nابعتلي ملف <code>.py</code> وأنا أرفعه وأشغّله.",
                [[{"text": "🔄 تحديث", "callback_data": "list"}]])
    lines = ["<b>السكربتات</b>"]
    rows = []
    for item in items[:limit]:
        state = STATE_LABEL.get(item.get("state"), item.get("state", "?"))
        lines.append(f"• <code>{esc(item['name'])}</code> — {state}")
        rows.append([
            {"text": f"▶️ {item['name'][:18]}", "callback_data": f"run:{item['id']}"},
            {"text": "⏹️ إيقاف", "callback_data": f"stop:{item['id']}"},
        ])
        rows.append([
            {"text": "📜 لوج", "callback_data": f"log:{item['id']}"},
            {"text": "⬇️ الملف", "callback_data": f"dl:{item['id']}"},
            {"text": "🗑️ حذف", "callback_data": f"del:{item['id']}"},
        ])
    rows.append([{"text": "🔄 تحديث", "callback_data": "list"}])
    return "\n".join(lines), rows


def find_script(sid: str) -> dict | None:
    res = exec_service.scripts()
    for item in res.get("scripts") or []:
        if item["id"] == sid:
            return item
    return None


def send_log(chat_id: int, sid: str) -> None:
    res = exec_service.log(sid, 0)
    if not res.get("ok"):
        send(chat_id, "مش قادر أجيب اللوج.\n" + esc(res.get("error", "")))
        return
    body = res.get("log") or "(اللوج فاضي)"
    if len(body) > LOG_CHUNK:
        body = "…" + body[-LOG_CHUNK:]
    state = STATE_LABEL.get(res.get("state"), res.get("state"))
    send(chat_id, f"<b>اللوج</b> — {state}\n<pre>{esc(body)}</pre>",
         [[{"text": "🔄 تحديث اللوج", "callback_data": f"log:{sid}"},
           {"text": "⏹️ إيقاف", "callback_data": f"stop:{sid}"}]])


# ------------------------------------------------------------------ updates
def handle_update(update: dict) -> None:
    try:
        if "callback_query" in update:
            on_callback(update["callback_query"])
        elif "message" in update:
            on_message(update["message"])
    except Exception as exc:  # noqa: BLE001
        print("bot error:", exc, flush=True)


def on_message(msg: dict) -> None:
    chat_id = msg["chat"]["id"]
    uid = msg.get("from", {}).get("id", 0)
    if uid != OWNER_ID:
        send(chat_id, f"البوت ده خاص.\nالآيدي بتاعك: <code>{uid}</code>")
        return
    if "document" in msg:
        on_document(chat_id, msg["document"])
        return
    text = (msg.get("text") or "").strip()
    if text in ("/start", "/help", "/menu"):
        send(chat_id,
             "<b>لوحة التشغيل</b>\nابعتلي ملف <code>.py</code> عشان أرفعه وأثبّت مكتباته وأشغّله، "
             "أو اختار من تحت.",
             [[{"text": "📂 السكربتات", "callback_data": "list"}]])
        return
    if text.startswith("/list"):
        body, kb = scripts_text()
        send(chat_id, body, kb)
        return
    if text.startswith("/log"):
        parts = text.split()
        if len(parts) > 1:
            send_log(chat_id, parts[1])
        else:
            send(chat_id, "استخدم <code>/log &lt;id&gt;</code> أو زر «📜 لوج».")
        return
    send(chat_id, "مش فاهم الأمر. جرب /start")


def on_document(chat_id: int, doc: dict) -> None:
    name = doc.get("file_name") or "script.py"
    if not name.lower().endswith(".py"):
        send(chat_id, "لازم ملف <code>.py</code> بس.")
        return
    got = tg("getFile", file_id=doc["file_id"])
    if not got.get("ok"):
        send(chat_id, "مش قادر أنزّل الملف من تليجرام: " + esc(got.get("description", "")))
        return
    url = f"{API_BASE}/file/bot{TOKEN}/{got['result']['file_path']}"
    try:
        with urllib.request.urlopen(url, timeout=90) as resp:
            data = resp.read()
    except Exception as exc:  # noqa: BLE001
        send(chat_id, f"فشل تنزيل الملف: {type(exc).__name__}")
        return
    send(chat_id, f"بنرفع <code>{esc(name)}</code> وبنثبّت مكتباته…")
    saved = exec_service.upload(name, data)
    if not saved.get("ok"):
        send(chat_id, "❌ " + esc(saved.get("error", "الرفع فشل")) +
             (("\n<pre>" + esc(saved.get("detail", "")) + "</pre>") if saved.get("detail") else ""))
        return
    script = saved["script"]
    note = saved.get("note") or ""
    ran = exec_service.run(script["id"])
    if not ran.get("ok"):
        send(chat_id, f"اترفع <code>{esc(script['name'])}</code> بس التشغيل فشل:\n" +
             esc(ran.get("error", "")))
        return
    send(chat_id,
         f"✅ اترفع <code>{esc(script['name'])}</code> ({len(data)} بايت)\n"
         f"📦 {esc(note)}\n▶️ اشتغل — {STATE_LABEL.get(ran.get('state'), ran.get('state'))}",
         [[{"text": "📜 اللوج", "callback_data": f"log:{script['id']}"},
           {"text": "⏹️ إيقاف", "callback_data": f"stop:{script['id']}"},
           {"text": "📂 القائمة", "callback_data": "list"}]])


def on_callback(cb: dict) -> None:
    data = cb.get("data") or ""
    cb_id = cb["id"]
    chat_id = cb["message"]["chat"]["id"]
    message_id = cb["message"]["message_id"]
    uid = cb.get("from", {}).get("id", 0)
    if uid != OWNER_ID:
        answer(cb_id, "البوت ده خاص.")
        return
    action, _, sid = data.partition(":")

    if action == "list":
        body, kb = scripts_text()
        edit(chat_id, message_id, body, kb)
        answer(cb_id)
        return

    if action == "run":
        res = exec_service.run(sid)
        answer(cb_id, "شغّلت" if res.get("ok") else "فشل التشغيل")
        if not res.get("ok"):
            send(chat_id, "❌ " + esc(res.get("error", "")))
            return
        send(chat_id, "▶️ شغال دلوقتي.",
             [[{"text": "📜 اللوج", "callback_data": f"log:{sid}"},
               {"text": "⏹️ إيقاف", "callback_data": f"stop:{sid}"}]])
        return

    if action == "stop":
        res = exec_service.stop(sid)
        answer(cb_id, "وقفت" if res.get("ok") else "فشل الإيقاف")
        if res.get("ok"):
            send(chat_id, f"⏹️ وقفت. (exit {res.get('exit_code')})")
        else:
            send(chat_id, "❌ " + esc(res.get("error", "")))
        return

    if action == "log":
        answer(cb_id)
        send_log(chat_id, sid)
        return

    if action == "dl":
        res = exec_service.source(sid)
        if not res.get("ok"):
            answer(cb_id, "مش قادر أجيب الملف")
            return
        import base64

        raw = base64.b64decode(res.get("source_b64") or "")
        tg_send_document(chat_id, res.get("name") or "script.py", raw)
        answer(cb_id, "بعتّ الملف")
        return

    if action == "del":
        script = find_script(sid)
        name = script["name"] if script else sid
        edit(chat_id, message_id,
             f"متأكد إنك عايز تحذف <code>{esc(name)}</code>؟",
             [[{"text": "🗑️ أيوه احذف", "callback_data": f"delyes:{sid}"},
               {"text": "↩️ رجوع", "callback_data": "list"}]])
        answer(cb_id)
        return

    if action == "delyes":
        res = exec_service.delete(sid)
        answer(cb_id, "اتحذف" if res.get("ok") else "فشل الحذف")
        body, kb = scripts_text()
        edit(chat_id, message_id, ("🗑️ اتحذف.\n\n" if res.get("ok") else "❌ فشل الحذف.\n\n") + body, kb)
        return

    answer(cb_id, "مش معروف")


# ------------------------------------------------------------------ routes
@app.post("/telegram/<secret>")
def webhook(secret: str):
    if not WEBHOOK_SECRET or secret != WEBHOOK_SECRET:
        abort(404)
    handle_update(request.get_json(silent=True) or {})
    return ("", 200)


@app.get("/")
def index():
    return jsonify(ok=True, service="telegram-bot", exec_url=EXEC_URL,
                   has_token=bool(TOKEN), owner=OWNER_ID)


@app.get("/internal/site")
def internal_site():
    """بيدي لخدمة التنفيذ بيانات الموقع عشان تحفظ السكربتات عليه (تخزين دائم)."""
    if not EXEC_KEY or request.headers.get("X-Exec-Key") != EXEC_KEY:
        abort(403)
    return jsonify(site_url=SITE_URL, site_password=SITE_PASSWORD)


@app.get("/healthz")
def healthz():
    return jsonify(ok=True)


@app.post("/setup/webhook")
def setup_webhook():
    base = os.environ.get("PUBLIC_URL") or request.host_url.rstrip("/")
    if request.headers.get("X-Setup-Key") != WEBHOOK_SECRET:
        abort(403)
    res = tg("setWebhook", url=f"{base}/telegram/{WEBHOOK_SECRET}",
             allowed_updates=["message", "callback_query"])
    res["webhook_url"] = f"{base}/telegram/{WEBHOOK_SECRET}"
    return jsonify(res)


@app.get("/setup/info")
def setup_info():
    if request.headers.get("X-Setup-Key") != WEBHOOK_SECRET:
        abort(403)
    return jsonify(me=tg("getMe"), webhook=tg("getWebhookInfo"),
                   exec_health=exec_service.health(),
                   scripts=exec_service.scripts())


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "7860"))
    app.run(host="0.0.0.0", port=port, threaded=True)
