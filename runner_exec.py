"""خدمة تنفيذ المشاريع — تشتغل على Render (فيها إنترنت).

البوت (@skdiruhbot) بيكلّمها: أي مستخدم يرفع ملف .py، الخدمة تثبّت مكتباته،
تشغّله، توقف، ترجّع اللوج وتحذف. كل مشروع مربوط بصاحبه (owner) عشان مفيش
مستخدم يشوف أو يتحكم في مشروع حد تاني.

وفيها لوحة استضافة بسيطة للأدمن على /panel/<key> بتعرض كل المشاريع وتشغيل/إيقاف.

المتغيرات:
    EXEC_KEY    سر مشترك بين البوت والخدمة (إلزامي)
    MAX_SCRIPTS عدد المشاريع المحفوظة (افتراضي 20)
    LOG_LIMIT   أقصى حجم لوج لكل مشروع بالبايت (افتراضي 200000)
"""

from __future__ import annotations

import ast
import base64
import hashlib
import os
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from contextlib import suppress

import http.cookiejar
import urllib.error
import urllib.parse
import urllib.request

from flask import Flask, Response, abort, jsonify, redirect, request

EXEC_KEY = os.environ.get("EXEC_KEY", "").strip()
MAX_SCRIPTS = int(os.environ.get("MAX_SCRIPTS", "20"))
PER_USER = int(os.environ.get("PER_USER", "3"))
LOG_LIMIT = int(os.environ.get("LOG_LIMIT", "200000"))
WORK_ROOT = os.environ.get("WORK_ROOT", "/tmp/scripts")
# مفتاح لوحة الاستضافة — مشتق من EXEC_KEY عشان منضيفش إعدادات جديدة على الاستضافة
PANEL_KEY = hashlib.sha256(("panel:" + EXEC_KEY).encode()).hexdigest()[:32]

# import name -> pip package (الشائع بس؛ الباقي بيجرب بنفس الاسم)
PIP_ALIASES = {
    "telebot": "pyTelegramBotAPI",
    "dotenv": "python-dotenv",
    "PIL": "Pillow",
    "cv2": "opencv-python",
    "yaml": "PyYAML",
    "bs4": "beautifulsoup4",
    "sklearn": "scikit-learn",
    "telethon": "Telethon",
    "dateutil": "python-dateutil",
    "Crypto": "pycryptodome",
    "jwt": "PyJWT",
    "OpenSSL": "pyOpenSSL",
    "google": "google-api-python-client",
    "pydub": "pydub",
    "moviepy": "moviepy",
    "psutil": "psutil",
    "redis": "redis",
    "pymongo": "pymongo",
    "psycopg2": "psycopg2-binary",
    "MySQLdb": "mysqlclient",
    "serial": "pyserial",
    "magic": "python-magic",
    "docx": "python-docx",
    "pptx": "python-pptx",
    "fitz": "PyMuPDF",
    "qrcode": "qrcode",
    "gtts": "gTTS",
    "speech_recognition": "SpeechRecognition",
    "pytz": "pytz",
    "tzlocal": "tzlocal",
    "flask": "Flask",
    "django": "Django",
    "fastapi": "fastapi",
    "uvicorn": "uvicorn",
    "aiohttp": "aiohttp",
    "httpx": "httpx",
    "requests": "requests",
    "pkg_resources": "setuptools<81",
    "setuptools": "setuptools<81",
    "apscheduler": "APScheduler",
    "cachetools": "cachetools",
}

BOT_URL = os.environ.get("BOT_URL", "").rstrip("/")

app = Flask(__name__)
_lock = threading.Lock()
_scripts: dict[str, dict] = {}
_restored = [False]

from site_store import make_store  # noqa: E402

store = make_store(BOT_URL, EXEC_KEY)


def _restore() -> None:
    """يرجّع السكربتات المحفوظة على الموقع بعد أي restart."""
    with _lock:
        if _restored[0]:
            return
        _restored[0] = True
    try:
        items = store.scripts()
    except Exception:  # noqa: BLE001
        items = []
    for item in items:
        stored = item.get("name") or "script.py"
        owner, label = 0, ""
        if "__" in stored:
            head, _, rest = stored.partition("__")
            if head.isdigit():
                owner, stored = int(head), rest
        if any(e["name"] == stored and e.get("owner") == owner for e in _scripts.values()):
            continue
        src = store.source(item.get("id", ""))
        if not src:
            continue
        entry = {"id": _new_id(), "name": stored, "source": src, "log": b"",
                 "proc": None, "uploaded_at": _now(), "restored": True,
                 "owner": owner, "owner_label": label}
        _scripts[entry["id"]] = entry


def _esc(text) -> str:
    return (str(text or "").replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def _now() -> float:
    return time.time()


def _safe_name(name: str) -> str:
    name = os.path.basename(name or "script.py")
    name = re.sub(r"[^A-Za-z0-9._-]", "_", name)
    return name if name.endswith(".py") else name + ".py"


def _new_id() -> str:
    return uuid.uuid4().hex[:10]


def _log_append(entry: dict, chunk: bytes) -> None:
    if not chunk:
        return
    with _lock:
        buf = entry["log"] + chunk
        if len(buf) > LOG_LIMIT:
            buf = buf[-LOG_LIMIT:]
        entry["log"] = buf


def _reader(entry: dict, stream) -> None:
    try:
        for line in iter(stream.readline, b""):
            _log_append(entry, line)
    except Exception:  # noqa: BLE001
        pass
    finally:
        with suppress(Exception):
            stream.close()


def _state(entry: dict) -> str:
    proc = entry.get("proc")
    if proc is None:
        return "stopped" if entry.get("started_at") else "idle"
    code = proc.poll()
    if code is None:
        return "running"
    entry["exit_code"] = code
    return "stopped" if entry.get("stopped_by_user") else "finished"


def _imports(source: str) -> list[str]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mods.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                mods.add(node.module.split(".")[0])
    std = set(getattr(sys, "stdlib_module_names", ()))
    return sorted(m for m in mods if m and m not in std and m != "__future__")


def _pkg_for(mod: str) -> str:
    return PIP_ALIASES.get(mod, mod)


def _installed_version(pkg: str) -> str | None:
    from importlib import metadata

    for name in (pkg, pkg.replace("-", "_"), pkg.replace("_", "-")):
        try:
            return metadata.version(name)
        except Exception:  # noqa: BLE001
            continue
    return None


PTB_V13_HINTS = ("Updater(", "use_context=True", "ParseMode", "Filters.", "telegram.ext import Updater")
PTB_V20_HINTS = ("Application.builder", "run_polling", "telegram.ext.Application")


def _requirement_for(source: str, mod: str) -> list[str]:
    if mod == "telegram":
        if any(h in source for h in PTB_V13_HINTS) and not any(h in source for h in PTB_V20_HINTS):
            # v13 محتاج urllib3 < 2 وإلا الاستيراد بيفشل
            return ["python-telegram-bot==13.15", "urllib3<2", "setuptools<81", "APScheduler"]
        return ["python-telegram-bot>=20"]
    return [PIP_ALIASES.get(mod, mod)]


def _spec_satisfied(spec: str) -> bool:
    import re as _re

    m = _re.match(r"^([A-Za-z0-9_.\-]+)\s*(==|>=|<=|>|<)?\s*([0-9][0-9A-Za-z.\-]*)?$", spec.strip())
    if not m:
        return False
    name, op, want = m.group(1), m.group(2), m.group(3)
    have = _installed_version(name)
    if have is None:
        return False
    if not op or not want:
        return True

    def _key(v: str):
        return tuple(int(x) if x.isdigit() else 0 for x in _re.split(r"[.\-+]", v)[:3])

    try:
        if op == "==":
            return _key(have) == _key(want)
        if op == ">=":
            return _key(have) >= _key(want)
        if op == "<=":
            return _key(have) <= _key(want)
        if op == ">":
            return _key(have) > _key(want)
        if op == "<":
            return _key(have) < _key(want)
    except Exception:  # noqa: BLE001
        return False
    return False


def _stray_telegram() -> bool:
    """حزمة اسمها telegram (غير python-telegram-bot) بتغطي على الموديول الصح."""
    from importlib import metadata

    try:
        metadata.version("telegram")
        return True
    except Exception:  # noqa: BLE001
        return False


def _plan_installs(source: str) -> list[str]:
    specs: list[str] = []
    for mod in _imports(source):
        if mod == "telegram" and _stray_telegram():
            specs.extend(_requirement_for(source, mod))
            continue
        for spec in _requirement_for(source, mod):
            if not _spec_satisfied(spec):
                specs.append(spec)
    return list(dict.fromkeys(specs))


def _installed(mod: str) -> bool:
    import importlib.util

    try:
        return importlib.util.find_spec(mod) is not None
    except (ImportError, ValueError):
        return False


def _install(pkgs: list[str]) -> tuple[bool, str]:
    if not pkgs:
        return True, ""
    if any(p.startswith("python-telegram-bot") for p in pkgs) and _stray_telegram():
        # نشيل الحزمة الغلط الأول عشان الموديول يبقى بتاع python-telegram-bot
        with suppress(Exception):
            subprocess.run([sys.executable, "-m", "pip", "uninstall", "-y", "-q", "telegram"],
                           capture_output=True, text=True, timeout=180)
    cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
           "--no-input", "-q", *pkgs]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=420)
    except subprocess.TimeoutExpired:
        return False, "تثبيت المكتبات خد أكتر من ٧ دقايق واتلغى."
    if res.returncode == 0:
        return True, ""
    tail = (res.stderr or res.stdout or "").strip().splitlines()[-6:]
    return False, "\n".join(tail)


def _workdir(entry: dict) -> str:
    path = os.path.join(WORK_ROOT, entry["id"])
    os.makedirs(path, exist_ok=True)
    return path


def _autoheal(entry: dict, source: str) -> bool:
    """لو الملف وقع بسبب import، جرّب النسخة المناسبة وأعد المحاولة."""
    if entry.get("healed"):
        return False
    text = entry.get("log", b"").decode("utf-8", "replace")
    if "ImportError" not in text and "ModuleNotFoundError" not in text:
        return False
    specs: list[str] = []
    m2 = re.search(r"No module named '([A-Za-z0-9_.]+)'", text)
    if m2:
        specs.extend(_requirement_for(source, m2.group(1).split(".")[0]))
    m = re.search(r"cannot import name '([A-Za-z0-9_]+)' from '([A-Za-z0-9_.]+)'", text)
    if m:
        root = m.group(2).split(".")[0]
        pkg = _pkg_for(root)
        have = _installed_version(pkg) or ""
        if root == "telegram" and not have.startswith("13"):
            specs.extend(["python-telegram-bot==13.15", "urllib3<2", "setuptools<81", "APScheduler"])
        elif root == "telegram" and have.startswith("13"):
            specs.append("python-telegram-bot>=20")
        elif root == "urllib3":
            specs.append("urllib3<2")
        else:
            specs.append(pkg)
    specs = list(dict.fromkeys(s for s in specs if s))
    if not specs:
        return False
    entry["healed"] = True
    _log_append(entry, ("[exec] محاولة إصلاح تلقائي: " + ", ".join(specs) + "\n").encode())
    ok, err = _install(specs)
    if not ok:
        _log_append(entry, ("[exec] فشل الإصلاح التلقائي:\n" + err + "\n").encode())
        return False
    return True


def _start(entry: dict) -> dict:
    source = entry["source"].decode("utf-8", "replace")
    if entry.get("install_error"):
        missing = _plan_installs(source)
        ok, err = _install(missing)
        if not ok:
            entry["install_error"] = err
            return {"ok": False, "error": "فشل تثبيت المكتبات: " + (err or "سبب غير معروف")}
        entry["install_error"] = ""
    missing = _plan_installs(source)
    if missing:
        _log_append(entry, ("[exec] بنثبّت: " + ", ".join(missing) + "\n").encode())
        ok, err = _install(missing)
        if not ok:
            entry["install_error"] = err
            _log_append(entry, ("[exec] فشل تثبيت المكتبات:\n" + err + "\n").encode())
            return {"ok": False, "error": "فشل تثبيت المكتبات: " + (err or "سبب غير معروف"),
                    "missing": missing}
    wd = _workdir(entry)
    script_path = os.path.join(wd, entry["name"])
    with open(script_path, "w", encoding="utf-8") as fh:
        fh.write(source)
    # بيئة نضيفة: من غير أي أسرار الخدمة (EXEC_KEY/SITE_PASSWORD...) عشان
    # مشروع مستخدم ميعرفش يتحكم في الخدمة أو في مشاريع غيره.
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": wd,
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "PYTHONUNBUFFERED": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "TZ": os.environ.get("TZ", "Africa/Cairo"),
    }
    entry["log"] = b""
    entry["stopped_by_user"] = False
    entry["exit_code"] = None
    entry["started_at"] = _now()
    proc = subprocess.Popen(
        [sys.executable, "-u", script_path],
        cwd=wd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    entry["proc"] = proc
    threading.Thread(target=_reader, args=(entry, proc.stdout), daemon=True).start()

    def _watch() -> None:
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            return
        if proc.returncode not in (0, None) and _autoheal(entry, source):
            _log_append(entry, "[exec] بنعيد التشغيل بعد تثبيت النسخة المناسبة...\n".encode())
            _start(entry)

    threading.Thread(target=_watch, daemon=True).start()
    return {"ok": True, "state": "running", "pid": proc.pid, "installed": missing}


def _stop(entry: dict) -> dict:
    proc = entry.get("proc")
    if proc is None or proc.poll() is not None:
        return {"ok": True, "state": _state(entry)}
    entry["stopped_by_user"] = True
    with suppress(Exception):
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    for _ in range(30):
        if proc.poll() is not None:
            break
        time.sleep(0.1)
    else:
        with suppress(Exception):
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    return {"ok": True, "state": "stopped", "exit_code": proc.poll()}


def _auth() -> None:
    if not EXEC_KEY or request.headers.get("X-Exec-Key") != EXEC_KEY:
        abort(403)


def _entry(script_id: str) -> dict:
    entry = _scripts.get(script_id)
    if not entry:
        abort(404)
    return entry


@app.get("/healthz")
def healthz():
    with suppress(Exception):
        _restore()
    return jsonify(ok=True, scripts=len(_scripts))


@app.post("/scripts")
def upsert():
    _auth()
    data = request.get_json(force=True, silent=True) or {}
    name = _safe_name(data.get("name") or "script.py")
    raw = data.get("source_b64")
    if not raw:
        return jsonify(ok=False, error="مفيش محتوى للملف"), 400
    try:
        source = base64.b64decode(raw)
    except Exception:  # noqa: BLE001
        return jsonify(ok=False, error="الملف مش مقروء"), 400
    owner = int(data.get("owner") or 0)
    owner_label = str(data.get("owner_label") or "")[:120]
    with _lock:
        existing = next((e for e in _scripts.values()
                         if e["name"] == name and e.get("owner") == owner), None)
        if existing is None:
            if len(_scripts) >= MAX_SCRIPTS:
                return jsonify(ok=False, error=f"وصلنا الحد ({MAX_SCRIPTS} مشروع). احذف واحد الأول."), 400
            mine = sum(1 for e in _scripts.values() if e.get("owner") == owner)
            if owner and mine >= PER_USER:
                return jsonify(ok=False,
                               error=f"وصلت الحد ({PER_USER} مشاريع). احذف مشروع قديم الأول."), 400
            existing = {"id": _new_id(), "name": name, "log": b"", "proc": None}
            _scripts[existing["id"]] = existing
        else:
            _stop(existing)
        existing["source"] = source
        existing["uploaded_at"] = _now()
        existing["install_error"] = ""
        existing["log"] = b""
        existing["owner"] = owner
        existing["owner_label"] = owner_label

    # تثبيت المكتبات الناقصة وقت الرفع نفسه
    text = source.decode("utf-8", "replace")
    missing = _plan_installs(text)
    note = ""
    if missing:
        _log_append(existing, ("[exec] بنثبّت: " + ", ".join(missing) + "\n").encode())
        ok, err = _install(missing)
        if not ok:
            existing["install_error"] = err
            _log_append(existing, ("[exec] فشل التثبيت:\n" + err + "\n").encode())
            return jsonify(ok=False,
                           error="الملف اترفع بس تثبيت المكتبات فشل: " + ", ".join(missing),
                           detail=err[-600:],
                           script={"id": existing["id"], "name": existing["name"]})
        note = "اتثبتت: " + ", ".join(missing)
    else:
        note = "كل المكتبات كانت موجودة"
    with suppress(Exception):
        store.upload(f"{owner}__{existing['name']}", source)
    return jsonify(ok=True, script={"id": existing["id"], "name": existing["name"]},
                   installed=missing, note=note)


@app.get("/scripts")
def list_scripts():
    _auth()
    _restore()
    out = []
    for e in sorted(_scripts.values(), key=lambda x: x.get("uploaded_at", 0), reverse=True):
        out.append({"id": e["id"], "name": e["name"], "state": _state(e),
                    "exit_code": e.get("exit_code"), "started_at": e.get("started_at"),
                    "uploaded_at": e.get("uploaded_at"),
                    "owner": e.get("owner") or 0,
                    "owner_label": e.get("owner_label") or ""})
    return jsonify(ok=True, scripts=out)


@app.delete("/scripts/<script_id>")
def delete(script_id: str):
    _auth()
    entry = _entry(script_id)
    _stop(entry)
    with _lock:
        _scripts.pop(script_id, None)
    return jsonify(ok=True)


@app.post("/scripts/<script_id>/run")
def run(script_id: str):
    _auth()
    entry = _entry(script_id)
    if _state(entry) == "running":
        return jsonify(ok=True, state="running", note="شغال أصلًا")
    return jsonify(_start(entry))


@app.post("/scripts/<script_id>/stop")
def stop(script_id: str):
    _auth()
    return jsonify(_stop(_entry(script_id)))


@app.get("/scripts/<script_id>/log")
def log(script_id: str):
    _auth()
    entry = _entry(script_id)
    offset = int(request.args.get("offset", "0"))
    with _lock:
        buf = entry["log"]
    chunk = buf[offset:]
    return jsonify(ok=True, log=chunk.decode("utf-8", "replace"), offset=len(buf),
                   state=_state(entry), exit_code=entry.get("exit_code"))


@app.get("/scripts/<script_id>/source")
def source(script_id: str):
    _auth()
    entry = _entry(script_id)
    return jsonify(ok=True, name=entry["name"],
                   source_b64=base64.b64encode(entry["source"]).decode())


# ------------------------------------------------------------------ panel ----
PAGE = """<!doctype html><html dir="rtl" lang="ar"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>%(title)s</title>
<style>
body{font-family:system-ui,-apple-system,"Segoe UI",Tahoma,sans-serif;background:#0f172a;color:#e6edf7;margin:0;padding:18px}
a{color:#7dd3fc}h1{font-size:20px;margin:0 0 14px}
.card{background:#16233c;border:1px solid #24365a;border-radius:12px;padding:14px;margin-bottom:12px}
.name{font-size:17px;font-weight:700;margin-bottom:6px}
.meta{font-size:13px;color:#9db0cc;line-height:1.7}
.state-run{color:#4ade80}.state-off{color:#f59e0b}.state-done{color:#94a3b8}
.btn{display:inline-block;text-decoration:none;background:#2563eb;color:#fff;padding:8px 14px;border-radius:9px;font-size:14px;margin:4px 4px 0 0}
.btn.stop{background:#b91c1c}.btn.ghost{background:#334155}
pre{direction:ltr;text-align:left;unicode-bidi:plaintext;background:#0b1322;border:1px solid #24365a;border-radius:10px;padding:12px;overflow:auto;font-size:12px;line-height:1.5;max-height:420px;white-space:pre-wrap}
.empty{color:#9db0cc}
</style><body>%(body)s</body></html>"""


def _panel_ok() -> bool:
    return bool(PANEL_KEY) and request.args.get("k") == PANEL_KEY


def _panel_deny():
    return Response("مش مسموح", status=403, mimetype="text/plain")


@app.get("/panel")
def panel_home():
    if not _panel_ok():
        return _panel_deny()
    _restore()
    rows = []
    for e in sorted(_scripts.values(), key=lambda x: x.get("uploaded_at", 0), reverse=True):
        st = _state(e)
        cls = "state-run" if st == "running" else ("state-done" if st == "finished" else "state-off")
        label = {"running": "شغال", "stopped": "واقف", "finished": "خلص", "idle": "متوقف"}.get(st, st)
        rows.append(
            '<div class="card"><div class="name">%s</div>'
            '<div class="meta">صاحبه: %s — آيدي: %s<br>الحالة: <b class="%s">%s</b></div>'
            '<a class="btn" href="/panel/%s?k=%s">افتحه</a>'
            '<a class="btn ghost" href="/panel/%s/run?k=%s">تشغيل</a>'
            '<a class="btn stop" href="/panel/%s/stop?k=%s">إيقاف</a></div>'
            % (_esc(e["name"]), _esc(e.get("owner_label") or "غير معروف"),
               e.get("owner") or "?", cls, label,
               e["id"], PANEL_KEY, e["id"], PANEL_KEY, e["id"], PANEL_KEY))
    body = "<h1>لوحة الاستضافة — كل المشاريع (%d)</h1>" % len(_scripts)
    body += "".join(rows) if rows else '<div class="card empty">مفيش مشاريع لسه.</div>'
    return Response(PAGE % {"title": "لوحة الاستضافة", "body": body}, mimetype="text/html")


@app.get("/panel/<script_id>")
def panel_script(script_id: str):
    if not _panel_ok():
        return _panel_deny()
    entry = _entry(script_id)
    st = _state(entry)
    label = {"running": "شغال", "stopped": "واقف", "finished": "خلص", "idle": "متوقف"}.get(st, st)
    src = entry["source"].decode("utf-8", "replace")
    log = entry.get("log", b"").decode("utf-8", "replace")[-8000:]
    started = entry.get("started_at")
    if st == "running" and started:
        secs = int(_now() - started)
        uptime = "%dس %dد" % (secs // 3600, (secs % 3600) // 60)
    else:
        uptime = "—"
    uploaded = entry.get("uploaded_at")
    uploaded_txt = time.strftime("%Y-%m-%d %H:%M", time.localtime(uploaded)) if uploaded else "—"
    body = (
        '<h1>%s</h1><div class="card"><div class="meta">صاحبه: %s — آيدي: %s<br>'
        'الحالة: %s<br>مدة التشغيل: %s<br>آخر رفع: %s</div>'
        '<a class="btn ghost" href="/panel/%s/run?k=%s">تشغيل</a>'
        '<a class="btn stop" href="/panel/%s/stop?k=%s">إيقاف</a>'
        '<a class="btn" href="/panel?k=%s">رجوع للكل</a></div>'
        '<div class="card"><div class="name">الكود</div><pre>%s</pre></div>'
        '<div class="card"><div class="name">اللوج (بيتحدث كل ١٥ ثانية)</div>'
        '<pre id="logbox">%s</pre></div>'
        '<script>async function tick(){try{const r=await fetch("/panel/%s/log?k=%s",{cache:"no-store"});'
        'const t=await r.text();const b=document.getElementById("logbox");'
        'if(t!==b.textContent){b.textContent=t||"(اللوج فاضي)";b.scrollTop=b.scrollHeight;}}catch(e){}}'
        'setInterval(tick,15000);</script>'
        % (_esc(entry["name"]), _esc(entry.get("owner_label") or "غير معروف"),
           entry.get("owner") or "?", label, uptime, uploaded_txt,
           entry["id"], PANEL_KEY, entry["id"], PANEL_KEY, PANEL_KEY,
           _esc(src), _esc(log or "(اللوج فاضي)"), entry["id"], PANEL_KEY))
    return Response(PAGE % {"title": entry["name"], "body": body}, mimetype="text/html")


@app.get("/panel/<script_id>/log")
def panel_log(script_id: str):
    if not _panel_ok():
        return _panel_deny()
    entry = _entry(script_id)
    text = entry.get("log", b"").decode("utf-8", "replace")[-8000:] or "(اللوج فاضي)"
    return Response(text, mimetype="text/plain; charset=utf-8")


@app.route("/panel/<script_id>/<action>", methods=["GET", "POST"])
def panel_action(script_id: str, action: str):
    if not _panel_ok():
        return _panel_deny()
    entry = _entry(script_id)
    if action == "run":
        if _state(entry) != "running":
            _start(entry)
    elif action == "stop":
        _stop(entry)
    elif action == "delete":
        _stop(entry)
        with _lock:
            _scripts.pop(script_id, None)
        return redirect("/panel?k=%s" % PANEL_KEY)
    return redirect("/panel/%s?k=%s" % (script_id, PANEL_KEY))


class _Dispatch:
    """يوزّع الطلبات بين تطبيق التنفيذ وتطبيق البوت في نفس العملية."""

    def __init__(self, runner, bot) -> None:
        self.runner = runner
        self.bot = bot

    def __call__(self, environ, start_response):
        path = environ.get("PATH_INFO", "")
        target = self.runner if path.startswith(("/panel", "/scripts")) else self.bot
        return target(environ, start_response)


def _combined():
    import bot_service  # noqa: PLC0415
    return _Dispatch(app, bot_service.app)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "7860"))
    if os.environ.get("EMBED_BOT", "1") not in ("0", "false", "False"):
        from werkzeug.serving import run_simple
        run_simple("0.0.0.0", port, _combined(), threaded=True)
    else:
        app.run(host="0.0.0.0", port=port, threaded=True)
