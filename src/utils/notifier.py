"""Small outbound notifier used by the recording engine.

Targets Discord-compatible incoming webhooks (a plain ``{"content": ...}``
POST), but any URL that accepts that JSON works. Never blocks the caller.
"""
from __future__ import annotations

import threading

import requests

_TIMEOUT = 10


def send_webhook(url: str, title: str, message: str, kind: str = "info") -> bool:
    """POST one notification. Returns True on success."""
    if not url:
        return False
    content = f"**{title}**\n{message}" if title else message
    try:
        response = requests.post(
            url,
            json={"content": content, "username": "TikTok Live Recorder"},
            timeout=_TIMEOUT,
        )
        return 200 <= response.status_code < 300
    except Exception:
        return False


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
