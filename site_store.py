"""موديول التخزين الدائم على PythonAnywhere + استرجاع بعد الـrestart."""

import http.cookiejar
import json
import os
import threading
import urllib.parse
import urllib.request
import uuid


def make_store(bot_url: str, exec_key: str):
    """يرجّع كائن التخزين (site store) اللي بيكلّم موقع PythonAnywhere."""

    class SiteStore:
        def __init__(self) -> None:
            self.jar = http.cookiejar.CookieJar()
            self.opener = urllib.request.build_opener(
                urllib.request.HTTPCookieProcessor(self.jar))
            self.logged_in = False
            self.site_url = ""
            self.password = ""
            self.lock = threading.Lock()

        def _creds(self) -> bool:
            with self.lock:
                if self.site_url and self.password:
                    return True
                if not bot_url or not exec_key:
                    return False
                req = urllib.request.Request(
                    f"{bot_url}/internal/site", headers={"X-Exec-Key": exec_key})
                try:
                    with urllib.request.urlopen(req, timeout=30) as resp:
                        data = json.loads(resp.read().decode() or "{}")
                except Exception:
                    return False
                self.site_url = (data.get("site_url") or "").rstrip("/")
                self.password = data.get("site_password") or ""
                return bool(self.site_url and self.password)

        def login(self) -> bool:
            if self.logged_in:
                return True
            if not self._creds():
                return False
            body = urllib.parse.urlencode({"password": self.password}).encode()
            req = urllib.request.Request(f"{self.site_url}/login", data=body)
            try:
                with self.opener.open(req, timeout=30) as resp:
                    resp.read()
                self.logged_in = True
                return True
            except Exception:
                return False

        def upload(self, name: str, data: bytes) -> bool:
            if not self.login():
                return False
            boundary = "----store" + uuid.uuid4().hex
            head = (
                "--" + boundary + "\r\n"
                'Content-Disposition: form-data; name="file"; filename="' + name + '"\r\n'
                "Content-Type: text/x-python\r\n\r\n"
            ).encode()
            body = head + data + ("\r\n--" + boundary + "--\r\n").encode()
            req = urllib.request.Request(
                f"{self.site_url}/api/scripts", data=body,
                headers={"Content-Type": "multipart/form-data; boundary=" + boundary})
            try:
                with self.opener.open(req, timeout=60) as resp:
                    return bool(json.loads(resp.read().decode() or "{}").get("ok"))
            except Exception:
                return False

        def scripts(self) -> list:
            if not self.login():
                return []
            try:
                with self.opener.open(f"{self.site_url}/api/scripts", timeout=45) as resp:
                    return json.loads(resp.read().decode() or "{}").get("scripts", [])
            except Exception:
                return []

        def source(self, sid: str) -> bytes:
            if not self.login():
                return b""
            try:
                with self.opener.open(
                        f"{self.site_url}/api/scripts/{sid}/source", timeout=45) as resp:
                    return resp.read()
            except Exception:
                return b""

    return SiteStore()
