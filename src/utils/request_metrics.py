"""Thread-safe metrics for outbound TikTok requests.

The original counter API (``bump``/``snapshot``/``reset``) is unchanged so the
UI and existing callers keep working; outcome-derived metrics are additive.
Used both to verify rate-limit reductions and to show them in the UI.

AIMD is *not* implemented here.  :mod:`http_utils.pacing` owns the single AIMD
implementation; this module keeps only counters plus a bounded latency history
for the display-only p95, computed lazily in :func:`snapshot`.  When a real
pacer binds its factor through :func:`bind_factor_provider`, the displayed
factor is the pacer's actual factor rather than a second, drifting estimate.
"""
from __future__ import annotations

import math
import threading
from collections import defaultdict, deque

from http_utils import pacing as _pacing

_counts: dict[str, int] = defaultdict(int)
_lock = threading.Lock()

_HISTORY = 200
_latencies: deque[float] = deque(maxlen=_HISTORY)
_statuses: deque[int] = deque(maxlen=_HISTORY)
_rate_limit_hits = 0
_outcome_count = 0

# The legacy metrics API is also called directly (without a pacer) by older
# callers and tests.  Give it a RequestPacer with the per-response slow policy
# so there is still exactly one AIMD implementation and the historical numbers
# are unchanged.
_engine = _pacing.RequestPacer(_pacing.PacingPolicy(penalty_per_response=True))
_factor_provider = None


def bump(key: str, amount: int = 1) -> None:
    with _lock:
        _counts[key] += amount


def bind_factor_provider(provider=None) -> None:
    """Bind the AIMD factor shown by :func:`snapshot` to a live pacer.

    ``provider`` is a zero-argument callable (normally ``pacer.adaptive_factor``).
    Passing ``None`` restores the standalone metrics engine.  ``reset()`` clears
    the binding so test suites that call ``record_outcome`` directly keep their
    historical, self-contained behaviour.
    """
    global _factor_provider
    with _lock:
        _factor_provider = provider if callable(provider) else None


def snapshot() -> dict[str, int | float]:
    """Return counters plus bounded outcome-derived metrics.

    The four new keys (``rate_limit_hits``, ``p95_latency_ms``,
    ``adaptive_factor``, ``outcome_count``) are always present so callers can
    read them without ``get``.  Existing counter keys are untouched.
    """
    with _lock:
        result: dict[str, int | float] = dict(_counts)
        result["rate_limit_hits"] = int(_rate_limit_hits)
        # Sorting the bounded history is only needed by a snapshot, not by
        # every outcome.  This is display-only and never feeds AIMD.
        result["p95_latency_ms"] = int(_pacing.percentile(_latencies, 0.95))
        provider = _factor_provider
        engine = _engine
        result["outcome_count"] = int(_outcome_count)
    if provider is not None:
        try:
            result["adaptive_factor"] = float(provider())
        except Exception:
            result["adaptive_factor"] = float(engine.adaptive_factor())
    else:
        result["adaptive_factor"] = float(engine.adaptive_factor())
    return result


def record_outcome(
    kind: str,
    status: object,
    latency_ms: float,
    retry_after: object = None,
) -> None:
    """Fold one response into bounded history and update derived metrics.

    ``kind`` is kept for call-site clarity.  AIMD math lives in the pacer; the
    counters here are additive and independent of who fed the outcome (direct
    call or pacer ``on_outcome`` hook).
    """
    global _outcome_count, _rate_limit_hits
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
        if code in (429, 403):
            _rate_limit_hits += 1
    _engine.record_outcome(kind, code, latency, retry_after)


def reset() -> None:
    """Clear all counters, outcome history and any bound factor provider."""
    global _rate_limit_hits, _outcome_count, _engine, _factor_provider
    with _lock:
        _counts.clear()
        _latencies.clear()
        _statuses.clear()
        _rate_limit_hits = 0
        _outcome_count = 0
        _factor_provider = None
        _engine = _pacing.RequestPacer(
            _pacing.PacingPolicy(penalty_per_response=True)
        )
