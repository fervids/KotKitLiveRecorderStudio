"""Guided cookie import: drive a private Edge window and read its cookies.

Non-technical users should not have to install an extension or paste JSON.
This module opens Edge with a temporary profile and the DevTools protocol
enabled, lets the user sign in to TikTok, and reads the resulting cookies
straight from that browser session over CDP.

Only tiktok.com cookies are returned. Nothing is displayed or sent anywhere:
the values are handed directly to the local cookie store.
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

from gui.webapp.paths import ensure_app_data_dir
from utils.logger_manager import logger

TIKTOK_DOMAINS = ("tiktok.com", "tiktokv.com", "tiktokcdn.com", "byteimg.com")
LOGIN_URL = "https://www.tiktok.com/login/phone-or-email/email"
COOKIE_NAME = "sessionid"


def _edge_path() -> str | None:
    candidates = [
        shutil.which("msedge"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe"),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    return None


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class _CDP:
    """Tiny WebSocket JSON-RPC client for the DevTools protocol."""

    def __init__(self, url: str, timeout: float = 5.0):
        from urllib.parse import urlparse

        parsed = urlparse(url)
        self.host = parsed.hostname or "127.0.0.1"
        self.port = parsed.port or 80
        self.path = parsed.path or "/"
        self.timeout = timeout
        self.sock = None
        self._next_id = 0

    def connect(self):
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        request = (
            f"GET {self.path} HTTP/1.1\r\n"
            f"Host: {self.host}:{self.port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock = socket.create_connection((self.host, self.port), self.timeout)
        self.sock.settimeout(self.timeout)
        self.sock.sendall(request.encode("ascii"))
        response = b""
        while b"\r\n\r\n" not in response:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("DevTools WebSocket handshake closed")
            response += chunk
        if b"101" not in response.split(b"\r\n", 1)[0]:
            raise RuntimeError("DevTools WebSocket handshake failed")
        return self

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            finally:
                self.sock = None

    def _send_frame(self, payload: bytes):
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray([0x81])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(length.to_bytes(2, "big"))
        else:
            header.append(0x80 | 127)
            header.extend(length.to_bytes(8, "big"))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def _read_frame(self) -> bytes:
        def exact(n):
            data = b""
            while len(data) < n:
                chunk = self.sock.recv(n - len(data))
                if not chunk:
                    raise RuntimeError("DevTools WebSocket closed")
                data += chunk
            return data

        first = exact(2)
        opcode = first[0] & 0x0F
        length = first[1] & 0x7F
        if length == 126:
            length = int.from_bytes(exact(2), "big")
        elif length == 127:
            length = int.from_bytes(exact(8), "big")
        if first[1] & 0x80:
            mask = exact(4)
        else:
            mask = None
        payload = exact(length)
        if mask:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        if opcode == 0x9:  # ping -> pong
            self.sock.sendall(b"\x8a\x80" + os.urandom(4))
            return self._read_frame()
        if opcode == 0x8:
            raise RuntimeError("DevTools WebSocket closed by browser")
        return payload

    def call(self, method: str, params=None):
        self._next_id += 1
        call_id = self._next_id
        self._send_frame(json.dumps({
            "id": call_id, "method": method, "params": params or {},
        }).encode("utf-8"))
        while True:
            message = json.loads(self._read_frame().decode("utf-8"))
            if message.get("id") == call_id:
                if "error" in message:
                    raise RuntimeError(str(message["error"]))
                return message.get("result", {})


class CookieImport:
    """One guided browser session for importing TikTok cookies."""

    def __init__(self):
        self.proc = None
        self.profile = None
        self.port = None
        self.started_at = 0.0

    @property
    def active(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self) -> dict:
        browser = _edge_path()
        if not browser:
            raise RuntimeError("Microsoft Edge was not found on this PC")
        self.port = _free_port()
        runtime = ensure_app_data_dir() / "runtime"
        runtime.mkdir(parents=True, exist_ok=True)
        self.profile = runtime / f"cookie-import-{os.getpid()}-{int(time.time())}"
        self.profile.mkdir(parents=True, exist_ok=True)
        args = [
            browser,
            f"--remote-debugging-port={self.port}",
            f"--user-data-dir={self.profile}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-background-networking",
            "--remote-allow-origins=*",
            LOGIN_URL,
        ]
        self.proc = subprocess.Popen(args)
        self.started_at = time.time()
        logger.info("Cookie import helper started on port %s", self.port)
        return {"port": self.port, "url": LOGIN_URL}

    def _target(self):
        deadline = time.time() + 12
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{self.port}/json/list", timeout=1
                ) as response:
                    targets = json.load(response)
                for target in targets:
                    if target.get("type") == "page" and target.get("webSocketDebuggerUrl"):
                        return target
            except Exception:
                pass
            time.sleep(0.4)
        raise RuntimeError("The helper browser did not start in time")

    def read(self) -> dict:
        """Return TikTok cookies from the helper session, if any."""
        if not self.active:
            raise RuntimeError("The helper browser was closed. Start it again.")
        cdp = _CDP(self._target()["webSocketDebuggerUrl"]).connect()
        try:
            result = cdp.call("Network.getAllCookies")
        finally:
            cdp.close()
        cookies = {}
        for cookie in result.get("cookies", []):
            domain = str(cookie.get("domain", "")).lstrip(".")
            if not any(domain == d or domain.endswith("." + d) for d in TIKTOK_DOMAINS):
                continue
            value = cookie.get("value")
            if value:
                cookies[cookie["name"]] = value
        return {
            "cookies": cookies,
            "count": len(cookies),
            "logged_in": bool(cookies.get(COOKIE_NAME)),
        }

    def stop(self):
        proc, profile = self.proc, self.profile
        self.proc = self.profile = self.port = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception as exc:
                logger.warning("Cookie helper termination failed: %s", exc)
        if profile is not None:
            shutil.rmtree(profile, ignore_errors=True)
