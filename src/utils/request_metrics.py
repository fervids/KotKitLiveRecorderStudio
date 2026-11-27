"""Thread-safe metrics for outbound TikTok requests.

The original counter API (``bump``/``snapshot``/``reset``) is unchanged so the
UI and existing callers keep working; outcome-derived metrics are additive.
Used both to verify rate-limit reductions and to show them in the UI.
"""
from __future__ import annotations

import math
import threading
from collections import defaultdict, deque

_counts: dict[str, int] = defaultdict(int)
_lock = threading.Lock()

_HISTORY = 200
_latencies: deque[float] = deque(maxlen=_HISTORY)
_statuses: deque[int] = deque(maxlen=_HISTORY)
_rate_limit_hits = 0
_outcome_count = 0
_adaptive_factor = 1.0
_clean_streak = 0

# Same AIMD shape as http_utils.pacing: a multiplicative penalty for negative
# signals and a slow additive recovery, so a brief burst has a lasting but
# bounded effect on the reported factor.
_ADAPTIVE_MULTIPLIER = 1.5
_ADAPTIVE_ADDITIVE = 0.05
_ADAPTIVE_MAX = 8.0
_P95_SLOW_MS = 5_000.0
_CLEAN_BEFORE_RECOVERY = 2


def bump(key: str, amount: int = 1) -> None:
    with _lock:
        _counts[key] += amount


def _p95(values: deque[float]) -> int:
    """Nearest-rank 95th percentile of a bounded latency sample."""
    if not values:
        return 0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, math.ceil(0.95 * len(ordered)) - 1))
    return int(ordered[index])


def snapshot() -> dict[str, int | float]:
    """Return counters plus bounded outcome-derived metrics.

    The four new keys (``rate_limit_hits``, ``p95_latency_ms``,
    ``adaptive_factor``, ``outcome_count``) are always present so callers can
    read them without ``get``. Existing counter keys are untouched.
    """
    with _lock:
        result: dict[str, int | float] = dict(_counts)
        result["rate_limit_hits"] = int(_rate_limit_hits)
        result["p95_latency_ms"] = _p95(_latencies)
        result["adaptive_factor"] = float(_adaptive_factor)
        result["outcome_count"] = int(_outcome_count)
        return result


def record_outcome(
    kind: str,
    status: object,
    latency_ms: float,
    retry_after: object = None,
) -> None:
    """Fold one response into bounded history and update derived metrics.

    ``kind`` is kept for call-site clarity and ``retry_after`` is accepted for
    symmetry with the pacer (which owns cooldowns); neither is persisted here.
    """
    global _rate_limit_hits, _outcome_count, _adaptive_factor, _clean_streak

    try:
        latency = float(latency_ms)
    except (TypeError, ValueError):
        latency = 0.0
    if not math.isfinite(latency):
        latency = 0.0
    try:
        code = int(status)
    except (TypeError, ValueError):
        code = 0

    with _lock:
        _latencies.append(latency)
        _statuses.append(code)
        _outcome_count += 1
        throttled = code in (429, 403)
        if throttled or latency > _P95_SLOW_MS:
            # Penalise only the offending response. Using the rolling p95 here
            # re-applied the penalty to every later clean outcome and pinned
            # the factor at the cap after a single slow response.
            if throttled:
                _rate_limit_hits += 1
            _clean_streak = 0
            _adaptive_factor = min(
                _ADAPTIVE_MAX, _adaptive_factor * _ADAPTIVE_MULTIPLIER
            )
        else:
            _clean_streak += 1
            if (
                _adaptive_factor > 1.0
                and _clean_streak >= _CLEAN_BEFORE_RECOVERY
            ):
                _adaptive_factor = max(1.0, _adaptive_factor - _ADAPTIVE_ADDITIVE)


def reset() -> None:
    """Clear all counters and outcome history (same behaviour as before)."""
    global _rate_limit_hits, _outcome_count, _adaptive_factor, _clean_streak

    with _lock:
        _counts.clear()
        _latencies.clear()
        _statuses.clear()
        _rate_limit_hits = 0
        _outcome_count = 0
        _adaptive_factor = 1.0
        _clean_streak = 0
