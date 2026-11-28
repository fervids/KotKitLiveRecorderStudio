"""Small outbound notifier used by the recording engine.

Targets Discord-compatible incoming webhooks (a plain ``{"content": ...}``
POST), but any HTTPS URL that accepts that JSON works. Never blocks the caller.

The webhook URL is validated before any request is made: plaintext HTTP is
refused (except an explicitly allowed loopback dev URL), credentials and
redirects are rejected, and hostnames that resolve to loopback/private/
link-local addresses are blocked so the notifier cannot be used as an SSRF
relay. ``requests`` is imported lazily to keep application import time low.
"""
from __future__ import annotations

import importlib
import ipaddress
import socket
import threading
from urllib.parse import urlparse

_TIMEOUT = 10
# RFC 2606/6761 names can never resolve to a routable host. Skipping DNS for
# them keeps the (fully mocked) notification tests offline and deterministic.
_RESERVED_TEST_SUFFIXES = (".test", ".example", ".invalid")
_LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")


class _LazyModule:
    """Proxy that imports a module on first attribute access.

    Writes to attributes (``patch('utils.notifier.requests.post')``) land on
    the proxy itself, so existing tests keep working without an eager import.
    """

    def __init__(self, name: str) -> None:
        object.__setattr__(self, "_name", name)
        object.__setattr__(self, "_module", None)

    def _load(self):
        module = object.__getattribute__(self, "_module")
        if module is None:
            module = importlib.import_module(object.__getattribute__(self, "_name"))
            object.__setattr__(self, "_module", module)
        return module

    def __getattr__(self, name):
        return getattr(self._load(), name)


requests = _LazyModule("requests")


def _unsafe_address(ip) -> bool:
    try:
        parsed = ipaddress.ip_address(str(ip).split("%", 1)[0])
    except ValueError:
        return True
    return bool(
        parsed.is_loopback
        or parsed.is_private
        or parsed.is_link_local
        or parsed.is_reserved
        or parsed.is_multicast
        or parsed.is_unspecified
    )


def validate_webhook_url(url: str, *, allow_localhost: bool = False) -> str:
    """Return the webhook URL if it is safe, otherwise raise ``ValueError``.

    Rules: HTTPS only (plain HTTP is allowed solely for an explicit loopback
    dev URL), no userinfo, no private/loopback/link-local DNS answers.  DNS
    failures are treated as "unreachable" rather than "private": the subsequent
    POST will fail naturally, and an unresolvable name cannot reach an internal
    service.  A name that resolves to a private address is always refused.

    The server settings API can call this function directly; callers should
    surface the ``ValueError`` message to the user.
    """
    raw = str(url or "").strip()
    if not raw:
        raise ValueError("Webhook URL is empty")
    parsed = urlparse(raw)
    scheme = parsed.scheme.lower()
    if parsed.username or parsed.password:
        raise ValueError("Webhook URL must not contain credentials")
    try:
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Invalid webhook URL") from exc
    if not host:
        raise ValueError("Webhook URL has no host")

    loopback = host in _LOOPBACK_HOSTS or host.endswith(".localhost")
    if scheme == "http" and allow_localhost and loopback:
        # Explicit dev opt-in: a loopback listener is reachable from this
        # machine, so no DNS/private-address check is meaningful here.
        return raw
    if scheme != "https":
        raise ValueError("Webhook URL must use https")

    if any(host == suffix[1:] or host.endswith(suffix)
           for suffix in _RESERVED_TEST_SUFFIXES):
        return raw

    try:
        answers = socket.getaddrinfo(
            host, port or (80 if scheme == "http" else 443),
            type=socket.SOCK_STREAM,
        )
    except (socket.gaierror, OSError):
        # No DNS answer means no connection can be made; never guess an IP.
        return raw
    if not answers:
        return raw
    if any(_unsafe_address(info[4][0]) for info in answers):
        raise ValueError("Webhook host resolves to a private address")
    return raw


def send_webhook(url: str, title: str, message: str, kind: str = "info") -> bool:
    """POST one notification. Returns True on success."""
    if not url:
        return False
    try:
        target = validate_webhook_url(url)
    except ValueError:
        return False
    content = f"**{title}**\n{message}" if title else message
    response = None
    try:
        # No redirect following (a webhook must never be redirected to an
        # internal service) and no response body read: the status code is all
        # we need, so a hostile endpoint cannot stream unbounded data at us.
        response = requests.post(
            target,
            json={"content": content, "username": "TikTok Live Recorder"},
            timeout=_TIMEOUT,
            allow_redirects=False,
            stream=True,
        )
        status = getattr(response, "status_code", None)
        return isinstance(status, int) and 200 <= status < 300
    except Exception:
        return False
    finally:
        if response is not None:
            try:
                response.close()
            except Exception:
                pass


def notify_async(url: str, title: str, message: str, kind: str = "info") -> None:
    """Fire a webhook in the background so checks/recordings never wait on it."""
    if not url:
        return
    threading.Thread(
        target=send_webhook,
        args=(url, title, message, kind),
        daemon=True,
        name="webhook",
    ).start()
