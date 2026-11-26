"""Thread-safe counters for outbound TikTok requests.

Used both to verify rate-limit reductions and to show them in the UI.
"""
from __future__ import annotations

import threading
from collections import defaultdict

_counts: dict[str, int] = defaultdict(int)
_lock = threading.Lock()


def bump(key: str, amount: int = 1) -> None:
    with _lock:
        _counts[key] += amount


def snapshot() -> dict[str, int]:
    with _lock:
        return dict(_counts)


def reset() -> None:
    with _lock:
        _counts.clear()
