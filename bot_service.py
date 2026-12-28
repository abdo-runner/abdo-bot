"""بوت تليجرام لاستضافة المشاريع — التشغيل على Render.

المستخدم بيبعت ملف مشروعه (.py) للبوت، والبوت:
  • يرفعه لخدمة التنفيذ (runner-exec) اللي بتثبّت المكتبات وتشغّله.
  • يقول لصاحبه «مشروعك شغّال» ويديله زرار تشغيل/إيقاف لمشروعه هو بس.
  • يبعت للأدمن إشعار فيه اسم المشروع ومين رفعه ولينك يفتحه ويوقفه من لوحة الاستضافة.
  • مفيش أي نسخ من ملفات المستخدمين بتتبعت للأدمن، ومفيش أي لينك موقع للمستخدم.

متغيّرات البيئة:
    EXEC_URL            رابط خدمة التنفيذ (إلزامي)
    EXEC_KEY            السر المشترك مع خدمة التنفيذ (إلزامي)
    TELEGRAM_BOT_TOKEN  توكن البوت
    BOT_OWNER_ID        آيدي تليجرام للأدمن
    BOT_WEBHOOK_SECRET  سر مسار الويبهوك
    SITE_URL / SITE_PASSWORD  بيانات موقع التخزين (اختياري، للتوافق)
    PORT                افتراضي 7860
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import urllib.error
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
LOG_CHUNK = 3000
PANEL_KEY = hashlib.sha256(("panel:" + EXEC_KEY).encode()).hexdigest()[:32]

TERMS = "«المشاريع بتتخزن على سيرفرات الخدمة وممكن تتم مراجعتها قبل أو بعد التشغيل»"
TERMS_TEXT = (
    "<b>الشروط</b>\n"
    "• المشاريع بتتخزن على سيرفرات الخدمة.\n"
    "• ممكن تتم مراجعتها قبل أو بعد التشغيل.\n"
    "• باستخدامك البوت، أنت موافق على الشروط دي."
)

app = Flask(__name__)

# ------------------------------------------------------- خدمة واحدة: بوت + تنفيذ
# لو EMBED_RUNNER=1 بنشيل خدمة التنفيذ جوه نفس الخدمة ونفس العملية:
# /scripts و /panel بيروحوا لـ runner_exec، وأي مسار تاني للبوت.
EMBED_RUNNER = os.environ.get("EMBED_RUNNER", "1") not in ("0", "false", "False")
PANEL_BASE = EXEC_URL


def _public_url() -> str:
    host = os.environ.get("RENDER_EXTERNAL_HOSTNAME", "").strip()
    if host:
        return "https://" + host
    return os.environ.get("PUBLIC_URL", "").rstrip("/") or EXEC_URL


class _Dispatch:
    def __init__(self, bot, runner) -> None:
        self.bot = bot
        self.runner = runner

    def __call__(self, environ, start_response):
        path = environ.get("PATH_INFO", "")
        target = self.runner if path.startswith(("/panel", "/scripts")) else self.bot
        return target(environ, start_response)


if EMBED_RUNNER:
    try:
        _port = os.environ.get("PORT", "7860")
        PANEL_BASE = _public_url()
        os.environ["BOT_URL"] = "http://127.0.0.1:" + _port
        import runner_exec as _runner  # noqa: E402
        app.wsgi_app = _Dispatch(app.wsgi_app, _runner.app)
        EXEC_URL = "http://127.0.0.1:" + _port
        print("embedded runner: on, panel base:", PANEL_BASE, flush=True)
    except Exception as _exc:  # noqa: BLE001
        print("embedded runner failed, keeping external exec:", _exc, flush=True)
        PANEL_BASE = EXEC_URL


def _set_description() -> None:
    """سطر وصف البوت في تليجرام — بيوجّه للشروط من غير زرار زيادة."""
    if not TOKEN:
        return
    res = tg("setMyDescription",
             description="استضافة مشاريع بايثون. الشروط والأحكام: /terms")
    print("setMyDescription:", res.get("ok"), res.get("description", ""), flush=True)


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


def send(chat_id: int, text: str, keyboard: list | None = None) -> dict:
    payload: dict = {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                     "disable_web_page_preview": True}
    if keyboard:
        payload["reply_markup"] = {"inline_keyboard": keyboard}
    return tg("sendMessage", **payload)


def edit(chat_id: int, message_id: int, text: str, keyboard: list | None = None) -> dict:
    payload: dict = {"chat_id": chat_id, "message_id": message_id, "text": text,
                     "parse_mode": "HTML", "disable_web_page_preview": True}
    if keyboard:
        payload["reply_markup"] = {"inline_keyboard": keyboard}
    return tg("editMessageText", **payload)


def answer(cb_id: str, text: str = "") -> None:
    tg("answerCallbackQuery", callback_query_id=cb_id, text=text)


def esc(text: str) -> str:
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ------------------------------------------------------------------ exec api
class Exec:
    def __init__(self, base: str, key: str) -> None:
        self.base = base.rstrip("/")
        self.key = key

    def _call(self, method: str, path: str, payload: dict | None = None) -> dict:
        if not self.base:
            return {"ok": False, "error": "خدمة التنفيذ مش مضبوطة"}
        url = f"{self.base}{path}"
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "X-Exec-Key": self.key, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=180) as resp:
                return json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as exc:
            try:
                return json.loads(exc.read().decode())
            except Exception:  # noqa: BLE001
                return {"ok": False, "error": f"خدمة التنفيذ رجّعت HTTP {exc.code}"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"مش قادر أوصل لخدمة التنفيذ ({type(exc).__name__})"}

    def health(self) -> dict:
        return self._call("GET", "/healthz")

    def upload(self, name: str, data: bytes, owner: int, owner_label: str) -> dict:
        return self._call("POST", "/scripts", {
            "name": name,
            "source_b64": base64.b64encode(data).decode(),
            "owner": owner,
            "owner_label": owner_label,
        })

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
               "idle": "⚪️ متوقف"}


def panel_link(sid: str) -> str:
    return f"{PANEL_BASE}/panel/{sid}?k={PANEL_KEY}"


def who(uid: int, user: dict) -> str:
    """وصف مختصر لصاحب المشروع."""
    name = " ".join(p for p in [user.get("first_name"), user.get("last_name")] if p).strip()
    handle = f"@{user['username']}" if user.get("username") else ""
    bits = [b for b in [name, handle] if b]
    return " — ".join(bits) if bits else str(uid)


def my_scripts(uid: int, user: dict) -> list:
    res = exec_service.scripts()
    items = res.get("scripts") or []
    if uid == OWNER_ID:
        return items
    return [s for s in items if s.get("owner") == uid]


def find_script(sid: str) -> dict | None:
    res = exec_service.scripts()
    for item in res.get("scripts") or []:
        if item["id"] == sid:
            return item
    return None


def can_touch(uid: int, script: dict | None) -> bool:
    if not script:
        return False
    return uid == OWNER_ID or script.get("owner") == uid


def scripts_text(uid: int, user: dict):
    items = my_scripts(uid, user)
    if not items:
        return ("مفيش مشاريع عندك لسه.\n"
                "ابعت ملف مشروعك (<code>.py</code>) وأنا أرفعه وأشغّله.",
                [[{"text": "📤 ارفع مشروع", "callback_data": "upload"}]])
    lines = ["<b>مشاريعك</b>" if uid != OWNER_ID else "<b>كل المشاريع</b>"]
    rows = []
    for item in items[:8]:
        state = STATE_LABEL.get(item.get("state"), item.get("state", "?"))
        owner = "" if uid == OWNER_ID else ""
        if uid == OWNER_ID and item.get("owner_label"):
            owner = f" — {esc(item['owner_label'])}"
        lines.append(f"• <code>{esc(item['name'])}</code> — {state}{owner}")
        if item.get("state") == "running":
            rows.append([{"text": f"⏹️ وقف {item['name'][:16]}", "callback_data": f"stop:{item['id']}"}])
        else:
            rows.append([{"text": f"▶️ شغّل {item['name'][:16]}", "callback_data": f"run:{item['id']}"}])
        rows.append([{"text": "📜 اللوج", "callback_data": f"log:{item['id']}"},
                     {"text": "🗑️ حذف", "callback_data": f"del:{item['id']}"}])
    rows.append([{"text": "🔄 تحديث", "callback_data": "list"}])
    return "\n".join(lines), rows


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
    user = msg.get("from", {}) or {}
    uid = user.get("id", 0)
    if "document" in msg:
        on_document(chat_id, uid, user, msg["document"])
        return
    text = (msg.get("text") or "").strip()
    if text in ("/start", "/help", "/menu"):
        send(chat_id,
             "<b>أهلاً بيك في استضافة المشاريع 👋</b>\n"
             "ابعت ملف مشروعك (<code>.py</code>) وأنا أرفعه وأشغّله على طول.",
             [[{"text": "📤 ارفع مشروع", "callback_data": "upload"},
               {"text": "📂 مشاريعي", "callback_data": "list"}]])
        return
    if text.startswith("/terms"):
        send(chat_id, TERMS_TEXT)
        return
    if text.startswith("/list"):
        body, kb = scripts_text(uid, user)
        send(chat_id, body, kb)
        return
    if text.startswith("/log"):
        parts = text.split()
        if len(parts) > 1 and can_touch(uid, find_script(parts[1])):
            send_log(chat_id, parts[1])
        else:
            send(chat_id, "استخدم /log &lt;id&gt; أو زر «📜 اللوج» من مشاريعي.")
        return
    if text.startswith("/panel") and uid == OWNER_ID:
        send(chat_id, f'<a href="{PANEL_BASE}/panel?k={PANEL_KEY}">لوحة الاستضافة</a>')
        return
    send(chat_id, "ابعتلي ملف مشروعك (<code>.py</code>) وأنا أشغّله.\n"
                  "أو اكتب /start للقائمة.")


def on_document(chat_id: int, uid: int, user: dict, doc: dict) -> None:
    name = doc.get("file_name") or "project.py"
    if not name.lower().endswith(".py"):
        send(chat_id, "لازم ملف <code>.py</code> — ده اللي الخدمة بتشغّله دلوقتي.")
        return
    got = tg("getFile", file_id=doc["file_id"])
    if not got.get("ok"):
        send(chat_id, "مش قادر أنزّل الملف: " + esc(got.get("description", "")))
        return
    url = f"{API_BASE}/file/bot{TOKEN}/{got['result']['file_path']}"
    try:
        with urllib.request.urlopen(url, timeout=120) as resp:
            data = resp.read()
    except Exception as exc:  # noqa: BLE001
        send(chat_id, f"فشل تنزيل الملف ({type(exc).__name__}).")
        return
    send(chat_id, f"بنرفع <code>{esc(name)}</code> وبنشغّله…")
    label = who(uid, user)
    saved = exec_service.upload(name, data, uid, label)
    if not saved.get("ok"):
        send(chat_id, "❌ " + esc(saved.get("error", "الرفع فشل")) +
             (("\n<pre>" + esc(saved.get("detail", "")) + "</pre>") if saved.get("detail") else ""))
        return
    script = saved["script"]
    ran = exec_service.run(script["id"])
    running = bool(ran.get("ok"))
    state = STATE_LABEL.get(ran.get("state"), ran.get("state")) if running else "⏹️ واقف"
    send(chat_id,
         ("✅ <b>مشروعك شغّال</b>\n" if running else "⚠️ <b>مشروعك اترفع بس التشغيل محتاج مراجعة</b>\n")
         + f"📦 المشروع: <code>{esc(script['name'])}</code>\n"
         + f"الحالة: {state}",
         [[{"text": "⏹️ وقف المشروع", "callback_data": f"stop:{script['id']}"},
           {"text": "📜 اللوج", "callback_data": f"log:{script['id']}"}],
          [{"text": "📂 مشاريعي", "callback_data": "list"}]])
    if uid != OWNER_ID:
        notify_admin(script, uid, label, running)


def notify_admin(script: dict, uid: int, label: str, running: bool) -> None:
    """إشعار الأدمن: اسم المشروع + مين رفعه + لينك من لوحة الاستضافة (من غير أي ملفات)."""
    link = panel_link(script["id"])
    send(OWNER_ID,
         "📥 <b>مشروع جديد اترفع</b>\n"
         f"📦 الاسم: <code>{esc(script['name'])}</code>\n"
         f"👤 اللي رفعه: {esc(label)}\n"
         f"🆔 الآيدي: <code>{uid}</code>\n"
         f"▶️ الحالة: {'شغال' if running else 'محتاج مراجعة'}\n"
         f'🔗 <a href="{link}">افتحه من لوحة الاستضافة</a>',
         [[{"text": "🔗 لوحة الاستضافة", "url": link}],
          [{"text": "⏹️ وقّفه", "callback_data": f"stop:{script['id']}"}]])


def on_callback(cb: dict) -> None:
    data = cb.get("data") or ""
    cb_id = cb["id"]
    chat_id = cb["message"]["chat"]["id"]
    message_id = cb["message"]["message_id"]
    user = cb.get("from", {}) or {}
    uid = user.get("id", 0)
    action, _, sid = data.partition(":")

    if action == "upload":
        answer(cb_id)
        send(chat_id, "ابعت ملف المشروع (<code>.py</code>) في الشات وأنا أرفعه وأشغّله.")
        return

    if action == "terms":
        answer(cb_id)
        send(chat_id, TERMS_TEXT)
        return

    if action == "list":
        body, kb = scripts_text(uid, user)
        edit(chat_id, message_id, body, kb)
        answer(cb_id)
        return

    if not sid:
        answer(cb_id, "مش معروف")
        return

    script = find_script(sid)
    if not can_touch(uid, script):
        answer(cb_id, "المشروع ده مش بتاعك")
        return

    if action == "run":
        res = exec_service.run(sid)
        answer(cb_id, "شغّلناه" if res.get("ok") else "فشل التشغيل")
        if not res.get("ok"):
            send(chat_id, "❌ " + esc(res.get("error", "")))
            return
        send(chat_id, "▶️ مشروعك شغال دلوقتي.",
             [[{"text": "⏹️ وقفه", "callback_data": f"stop:{sid}"},
               {"text": "📜 اللوج", "callback_data": f"log:{sid}"}]])
        return

    if action == "stop":
        res = exec_service.stop(sid)
        answer(cb_id, "وقفناه" if res.get("ok") else "فشل الإيقاف")
        if res.get("ok"):
            send(chat_id, "⏹️ وقفنا المشروع. تقدر تشغّله تاني في أي وقت.",
                 [[{"text": "▶️ شغّله", "callback_data": f"run:{sid}"},
                   {"text": "📂 مشاريعي", "callback_data": "list"}]])
        else:
            send(chat_id, "❌ " + esc(res.get("error", "")))
        return

    if action == "log":
        answer(cb_id)
        send_log(chat_id, sid)
        return

    if action == "del":
        edit(chat_id, message_id,
             f"متأكد إنك عايز تحذف <code>{esc(script['name'])}</code>؟",
             [[{"text": "🗑️ أيوه احذف", "callback_data": f"delyes:{sid}"},
               {"text": "↩️ رجوع", "callback_data": "list"}]])
        answer(cb_id)
        return

    if action == "delyes":
        res = exec_service.delete(sid)
        answer(cb_id, "اتحذف" if res.get("ok") else "فشل الحذف")
        body, kb = scripts_text(uid, user)
        edit(chat_id, message_id, ("🗑️ اتحذف.\n\n" if res.get("ok") else "❌ فشل الحذف.\n\n") + body, kb)
        return

    answer(cb_id, "مش معروف")


if os.environ.get("SET_DESCRIPTION", "1") not in ("0", "false", "False"):
    try:
        _set_description()
    except Exception as _exc:  # noqa: BLE001
        print("setMyDescription failed:", _exc, flush=True)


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
    """بيانات موقع التخزين لخدمة التنفيذ."""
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
    app.run(host="0.0.0.0", port=port)
