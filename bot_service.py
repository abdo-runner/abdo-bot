"""
خدمة بوت تليجرام — تشتغل على استضافة ليها اتصال بالإنترنت، وبتكلّم API الموقع
على PythonAnywhere (بنفس كلمة سر الموقع). مفيش مخزن منفصل: كل حاجة على الموقع.

الإعداد (متغيّرات بيئة):
    SITE_URL          رابط الموقع، مثال https://abdomahmoud.pythonanywhere.com
    SITE_PASSWORD     كلمة سر الموقع (البوت بيعمل بيها تسجيل دخول)
    TELEGRAM_BOT_TOKEN  توكن البوت
    BOT_OWNER_ID      آيدي تليجرام المسموح له
    BOT_WEBHOOK_SECRET  كلمة سر مسار الـwebhook
    PORT              افتراضي 7860
"""

from __future__ import annotations

import http.cookiejar
import json
import mimetypes
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid

from flask import Flask, abort, jsonify, request

SITE_URL = os.environ.get("SITE_URL", "").rstrip("/")
SITE_PASSWORD = os.environ.get("SITE_PASSWORD", "")
TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
OWNER_ID = int(os.environ.get("BOT_OWNER_ID", "0") or 0)
WEBHOOK_SECRET = os.environ.get("BOT_WEBHOOK_SECRET", "")
API_BASE = os.environ.get("TELEGRAM_API_BASE", "https://api.telegram.org").rstrip("/")

app = Flask(__name__)

STATE_AR = {
    "running": "🟢 شغال",
    "stopped": "⏸️ واقف",
    "done": "✅ خلص",
    "error": "🔴 وقف بخطأ",
    "idle": "⚪️ متوقف",
}


# ------------------------------------------------------------------ تليجرام
def tg(method: str, **payload) -> dict:
    if not TOKEN:
        return {"ok": False, "description": "مفيش توكن"}
    req = urllib.request.Request(
        f"{API_BASE}/bot{TOKEN}/{method}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            return json.loads(resp.read().decode())
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "description": f"{type(exc).__name__}: {exc}"}


def tg_send_document(chat_id: int, filename: str, data: bytes) -> dict:
    boundary = "----bot" + uuid.uuid4().hex
    body = b"".join([
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{chat_id}\r\n".encode(),
        (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"{filename}\"\r\n"
            f"Content-Type: {mimetypes.guess_type(filename)[0] or 'application/octet-stream'}\r\n\r\n"
        ).encode(),
        data,
        f"\r\n--{boundary}--\r\n".encode(),
    ])
    req = urllib.request.Request(
        f"{API_BASE}/bot{TOKEN}/sendDocument",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode())
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "description": f"{type(exc).__name__}: {exc}"}


def send(chat_id: int, text: str, keyboard: list | None = None) -> dict:
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
    if keyboard:
        payload["reply_markup"] = {"inline_keyboard": keyboard}
    return tg("sendMessage", **payload)


def edit(chat_id: int, message_id: int, text: str, keyboard: list | None = None) -> dict:
    payload = {"chat_id": chat_id, "message_id": message_id, "text": text, "parse_mode": "HTML"}
    if keyboard:
        payload["reply_markup"] = {"inline_keyboard": keyboard}
    return tg("editMessageText", **payload)


# ------------------------------------------------------------------ الموقع
class Site:
    """عميل صغير لـAPI الموقع، بيسجّل دخول بكلمة السر ويحتفظ بالجلسة."""

    def __init__(self) -> None:
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.logged_in = False

    def login(self) -> bool:
        data = urllib.parse.urlencode({"password": SITE_PASSWORD}).encode()
        req = urllib.request.Request(f"{SITE_URL}/login", data=data)
        try:
            with self.opener.open(req, timeout=30) as resp:
                resp.read()
            self.logged_in = True
            return True
        except Exception:  # noqa: BLE001
            self.logged_in = False
            return False

    def _json(self, path: str, payload: dict | None = None) -> dict:
        if not self.logged_in and not self.login():
            return {"ok": False, "error": "مش قادر أدخل على الموقع بكلمة السر."}
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(
            f"{SITE_URL}{path}", data=data, headers={"Content-Type": "application/json"}
        )
        try:
            with self.opener.open(req, timeout=45) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                self.logged_in = False
                if self.login():
                    return self._json(path, payload)
            return {"ok": False, "error": f"الموقع رجّع {exc.code}"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}"}

    def scripts(self) -> list:
        return self._json("/api/scripts").get("scripts", [])

    def upload(self, filename: str, data: bytes) -> dict:
        boundary = "----site" + uuid.uuid4().hex
        body = b"".join([
            (
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
                f"Content-Type: text/x-python\r\n\r\n"
            ).encode(),
            data,
            f"\r\n--{boundary}--\r\n".encode(),
        ])
        if not self.logged_in and not self.login():
            return {"ok": False, "error": "مش قادر أدخل على الموقع."}
        req = urllib.request.Request(
            f"{SITE_URL}/api/scripts", data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        try:
            with self.opener.open(req, timeout=60) as resp:
                return json.loads(resp.read().decode())
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}"}

    def run(self, sid: str) -> dict:
        return self._json(f"/api/scripts/{sid}/run", {})

    def stop(self, sid: str) -> dict:
        return self._json(f"/api/scripts/{sid}/stop", {})

    def log(self, sid: str, offset: int = 0) -> dict:
        return self._json(f"/api/scripts/{sid}/log?offset={offset}")

    def source(self, sid: str) -> bytes:
        if not self.logged_in and not self.login():
            return b""
        try:
            with self.opener.open(f"{SITE_URL}/api/scripts/{sid}/source", timeout=45) as resp:
                return resp.read()
        except Exception:  # noqa: BLE001
            return b""


site = Site()


# ------------------------------------------------------------------ واجهة البوت
def scripts_text(limit: int = 8):
    items = site.scripts()[:limit]
    if not items:
        return ("مفيش سكربتات لسه.\nابعتلي ملف <code>.py</code> وأنا أحفظه على الموقع.",
                [[{"text": "🔄 تحديث", "callback_data": "list"}]])
    lines = [f"<b>السكربتات ({len(items)})</b>", ""]
    rows = []
    for s in items:
        lines.append(f"• <code>{s['name']}</code> — {STATE_AR.get(s['state'], s['state'])}")
        rows.append([
            {"text": f"▶️ {s['name'][:16]}", "callback_data": f"run:{s['id']}"},
            {"text": "⏹ إيقاف", "callback_data": f"stop:{s['id']}"},
            {"text": "📜 لوج", "callback_data": f"log:{s['id']}"},
            {"text": "📥 تحميل", "callback_data": f"dl:{s['id']}"},
        ])
    rows.append([{"text": "🔄 تحديث", "callback_data": "list"}])
    return ("\n".join(lines), rows)


def find_script(sid: str) -> dict | None:
    for s in site.scripts():
        if s["id"] == sid:
            return s
    return None


def esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def send_log(chat_id: int, sid: str) -> None:
    script = find_script(sid)
    if not script:
        send(chat_id, "السكربت مش موجود.")
        return
    data = site.log(sid, 0)
    text = (data.get("text") or "")[-3500:] or "(اللوج فاضي)"
    head = f"<b>{script['name']}</b> — {STATE_AR.get(data.get('state'), data.get('state'))}\n"
    send(chat_id, head + "<pre>" + esc(text) + "</pre>")


STATS = {"updates": 0, "owner_messages": 0}


def handle_update(update: dict) -> None:
    try:
        msg = update.get("message") or {}
        STATS["updates"] += 1
        uid = (msg.get("from") or {}).get("id")
        if uid == OWNER_ID:
            STATS["owner_messages"] += 1
    except Exception:
        pass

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
    if text in ("/start", "/help"):
        send(chat_id, "<b>لوحة التشغيل</b>\nابعتلي ملف <code>.py</code> عشان أرفعه على الموقع، أو اختار من تحت.",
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
        send(chat_id, f"مش قادر أنزّل الملف من تليجرام: {got.get('description')}")
        return
    url = f"{API_BASE}/file/bot{TOKEN}/{got['result']['file_path']}"
    try:
        with urllib.request.urlopen(url, timeout=60) as resp:
            data = resp.read()
    except Exception as exc:  # noqa: BLE001
        send(chat_id, f"فشل تنزيل الملف: {type(exc).__name__}")
        return
    saved = site.upload(name, data)
    if not saved.get("ok"):
        send(chat_id, f"الموقع رفض الملف: {saved.get('error')}")
        return
    script = saved["script"]
    send(chat_id, f"تم رفع <code>{script['name']}</code> على الموقع ({len(data)} بايت).",
         [[{"text": "▶️ تشغيل", "callback_data": f"run:{script['id']}"},
           {"text": "📂 القائمة", "callback_data": "list"}]])


def on_callback(cb: dict) -> None:
    chat_id = cb["message"]["chat"]["id"]
    message_id = cb["message"]["message_id"]
    uid = cb.get("from", {}).get("id", 0)
    tg("answerCallbackQuery", callback_query_id=cb["id"])
    if uid != OWNER_ID:
        send(chat_id, f"البوت ده خاص.\nالآيدي بتاعك: <code>{uid}</code>")
        return
    action, _, sid = (cb.get("data") or "").partition(":")
    if action == "list" or not action:
        body, kb = scripts_text()
        edit(chat_id, message_id, body, kb)
        return
    if action == "run":
        res = site.run(sid)
        send(chat_id, f"▶️ شغّلت <code>{sid}</code>." if res.get("ok") else f"مش قادر أشغّله: {res.get('error')}",
             [[{"text": "📜 لوج", "callback_data": f"log:{sid}"},
               {"text": "⏹ إيقاف", "callback_data": f"stop:{sid}"}]])
    elif action == "stop":
        res = site.stop(sid)
        send(chat_id, "⏹ وقفت السكربت." if res.get("ok") else f"الإيقاف فشل: {res.get('error')}")
    elif action == "log":
        send_log(chat_id, sid)
    elif action == "dl":
        script = find_script(sid)
        data = site.source(sid)
        if not data:
            send(chat_id, "مش قادر أجيب الملف من الموقع.")
            return
        tg_send_document(chat_id, script["name"] if script else "script.py", data)


# ------------------------------------------------------------------ routes
@app.post("/telegram/<secret>")
def webhook(secret: str):
    if not WEBHOOK_SECRET or secret != WEBHOOK_SECRET:
        abort(404)
    handle_update(request.get_json(silent=True) or {})
    return ("", 200)


@app.get("/")
def index():
    return jsonify(ok=True, service="telegram-bot", site=SITE_URL, has_token=bool(TOKEN),
                   has_site_pass=bool(SITE_PASSWORD), owner=OWNER_ID, stats=STATS)


@app.get("/healthz")
def healthz():
    return jsonify(ok=True)


@app.post("/setup/webhook")
def setup_webhook():
    """يسجّل الـwebhook على رابط الخدمة نفسها."""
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
    return jsonify(me=tg("getMe"), webhook=tg("getWebhookInfo"), site_login=site.login())


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "7860"))
    app.run(host="0.0.0.0", port=port, threaded=True)
