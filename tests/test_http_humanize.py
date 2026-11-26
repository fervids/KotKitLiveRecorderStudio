"""Contract tests for the human-like, polite HTTP client.

Everything here is offline and deterministic: clocks, sleeps, RNGs and HTTP
sessions are injected/faked. Modules being added in parallel are imported
defensively so a partially integrated tree skips (with an explicit reason)
instead of breaking collection of the whole suite.
"""
from __future__ import annotations

import email.utils
import inspect
import random
import re
import statistics
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from tests._path import *  # noqa: F401,F403  (adds src/ to sys.path)
import gui  # noqa: F401  (pin the package so root gui.py cannot shadow it)
from http_utils import http_client as hc
from utils import request_metrics

try:  # being implemented in parallel
    from http_utils import fingerprint as fp
except Exception:  # pragma: no cover - only while integration is pending
    fp = None
try:  # already landed, but keep the import defensive for a partial tree
    from http_utils import pacing as pc
except Exception:  # pragma: no cover
    pc = None


TIKTOK_URL = "https://www.tiktok.com/@creator/live"
TIKTOK_REFERER = "https://www.tiktok.com/"
DEVICE_ID = "12345678901234567890"
FAKE_COOKIES = {
    "sessionid": "SECRET_SESSION",
    "sessionid_ss": "SECRET_SESSION_SS",
    "msToken": "SECRET_MS_TOKEN",
}

_BRAND_RE = re.compile(r'["\']?([A-Za-z0-9_ .\-/]+?)["\']?\s*;\s*v=["\']?(\d+)')
_GREASE_BRANDS = {"notabrand"}


def _require(module, name):
    if module is None:
        pytest.skip(f"{name} is not implemented yet (pending integration)")
    return module


def _lower(headers):
    return {str(k).lower(): str(v) for k, v in dict(headers).items()}


def _blob(headers):
    """Lower-cased flat view, handy for 'must not leak X' assertions."""
    return " ".join(f"{k}={v}" for k, v in _lower(headers).items()).lower()


def _brand_versions(headers):
    """Brand versions in Sec-Ch-Ua*, ignoring the rotating GREASE brand."""
    versions = []
    for key, value in _lower(headers).items():
        if not key.startswith("sec-ch-ua"):
            continue
        for brand, version in _BRAND_RE.findall(value):
            normalised = re.sub(r"[^a-z0-9]", "", brand.lower())
            if normalised not in _GREASE_BRANDS:
                versions.append(version)
    return versions


class FakeClock:
    """Callable monotonic clock that also exposes .time()/.now()."""

    def __init__(self, start: float = 1_000.0):
        self.t = start

    def __call__(self) -> float:
        return self.t

    def time(self) -> float:
        return self.t

    def now(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class SleepRecorder:
    def __init__(self):
        self.calls = []

    def __call__(self, seconds):
        self.calls.append(seconds)


class FakeCookieJar:
    def __init__(self):
        self.values = {}

    def update(self, other):
        self.values.update(dict(other))

    def get(self, key, default=None):
        return self.values.get(key, default)


class FakeSession:
    """Minimal requests-like session: records state, refuses real I/O."""

    def __init__(self):
        self.headers = {}
        self.cookies = FakeCookieJar()
        self.proxies = {}

    def get(self, *args, **kwargs):
        raise AssertionError("no network allowed in this test suite")

    def post(self, *args, **kwargs):
        raise AssertionError("no network allowed in this test suite")


@pytest.fixture(autouse=True)
def _reset_request_metrics():
    """request_metrics keeps module-level state; isolate every test."""
    request_metrics.reset()
    yield
    request_metrics.reset()


@pytest.fixture
def fingerprint():
    return _require(fp, "http_utils.fingerprint")


@pytest.fixture
def pacing():
    return _require(pc, "http_utils.pacing")


@pytest.fixture
def fake_client(monkeypatch):
    """HttpClient with no curl session, no proxy check and fake cookies."""
    monkeypatch.setattr(hc, "is_termux", lambda: True, raising=False)
    monkeypatch.setattr(hc.requests, "Session", FakeSession)
    monkeypatch.setattr(
        hc.requests,
        "get",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("proxy check hit the network")),
    )
    client = hc.HttpClient(cookies=FAKE_COOKIES, device_id=DEVICE_ID)
    return client


# ---------------------------------------------------------------------------
# 1. Fingerprint invariants
# ---------------------------------------------------------------------------


def test_kind_constants_match_contract(fingerprint):
    assert fingerprint.KIND_NAV == "web_navigation"
    assert fingerprint.KIND_XHR == "web_xhr"
    assert fingerprint.KIND_MEDIA == "web_media"
    assert fingerprint.KIND_API == "third_party_api"


def test_ua_major_matches_client_hints_and_impersonate_target(fingerprint):
    profile = fingerprint.BrowserProfile()
    match = re.search(r"Chrome/(\d+)\.", profile.user_agent())
    assert match, profile.user_agent()
    major = match.group(1)

    assert major == "136"
    assert profile.impersonate_target() == f"chrome{major}"

    for kind in (fingerprint.KIND_NAV, fingerprint.KIND_XHR):
        headers = profile.full_headers(kind, url=TIKTOK_URL)
        versions = _brand_versions(headers)
        assert versions, f"no Sec-Ch-Ua versions for {kind}"
        assert set(versions) == {major}, (kind, versions)


def test_locale_and_no_obsolete_grease_brand(fingerprint):
    profile = fingerprint.BrowserProfile()
    assert profile.full_headers(fingerprint.KIND_NAV)["Accept-Language"] == "en-US,en;q=0.9"
    assert profile.full_headers(fingerprint.KIND_XHR)["Accept-Language"] == "en-US,en;q=0.9"
    for kind in (
        fingerprint.KIND_NAV,
        fingerprint.KIND_XHR,
        fingerprint.KIND_MEDIA,
        fingerprint.KIND_API,
    ):
        for headers in (
            profile.headers_for(kind, url=TIKTOK_URL),
            profile.full_headers(kind, url=TIKTOK_URL),
        ):
            assert "not/a)brand" not in _blob(headers)


@pytest.mark.parametrize("kind_attr", ["KIND_NAV", "KIND_XHR", "KIND_MEDIA", "KIND_API"])
def test_none_fetch_site_never_travels_with_a_referer(fingerprint, kind_attr):
    profile = fingerprint.BrowserProfile()
    kind = getattr(fingerprint, kind_attr)
    for headers in (
        profile.headers_for(kind, url=TIKTOK_URL, referer=TIKTOK_REFERER),
        profile.full_headers(kind, url=TIKTOK_URL, referer=TIKTOK_REFERER),
    ):
        low = _lower(headers)
        assert not (low.get("sec-fetch-site") == "none" and "referer" in low), low


def test_xhr_headers_request_cors_without_navigation_fields(fingerprint):
    profile = fingerprint.BrowserProfile()
    nav = profile.full_headers(fingerprint.KIND_NAV, url=TIKTOK_URL)
    effective = {**nav, **profile.headers_for(fingerprint.KIND_XHR, url=TIKTOK_URL)}
    for headers in (profile.full_headers(fingerprint.KIND_XHR, url=TIKTOK_URL), effective):
        low = _lower(headers)
        assert low.get("sec-fetch-mode") == "cors", low
        assert low.get("sec-fetch-dest") == "empty", low
        assert "upgrade-insecure-requests" not in low, low
        assert "sec-fetch-user" not in low, low


@pytest.mark.parametrize("kind_attr", ["KIND_MEDIA", "KIND_API"])
def test_media_and_third_party_headers_have_no_browser_metadata(fingerprint, kind_attr):
    profile = fingerprint.BrowserProfile(device_id=DEVICE_ID)
    kind = getattr(fingerprint, kind_attr)
    for headers in (
        profile.headers_for(kind, url="https://cdn.example/flv", referer=TIKTOK_REFERER),
        profile.full_headers(kind, url="https://cdn.example/flv", referer=TIKTOK_REFERER),
    ):
        low = _lower(headers)
        assert not any(k.startswith("sec-fetch-") for k in low), low
        assert not any(k.startswith("sec-ch-ua") for k in low), low
        assert "x-device-id" not in low, low
        assert "upgrade-insecure-requests" not in low, low


def test_full_headers_are_a_coherent_complete_set(fingerprint):
    profile = fingerprint.BrowserProfile()
    nav = profile.full_headers(fingerprint.KIND_NAV, url=TIKTOK_URL, referer=TIKTOK_REFERER)
    low = _lower(nav)
    for key in (
        "user-agent",
        "accept",
        "accept-language",
        "sec-fetch-site",
        "sec-fetch-mode",
        "sec-fetch-dest",
        "upgrade-insecure-requests",
    ):
        assert key in low, (key, low)
    assert low["user-agent"] == profile.user_agent()
    assert low["accept-language"] == "en-US,en;q=0.9"
    assert low["sec-fetch-mode"] == "navigate"
    assert low["sec-fetch-dest"] == "document"
    assert low["sec-fetch-site"] != "none"
    assert low["referer"] == TIKTOK_REFERER

    for kind in (
        fingerprint.KIND_NAV,
        fingerprint.KIND_XHR,
        fingerprint.KIND_MEDIA,
        fingerprint.KIND_API,
    ):
        low = _lower(profile.full_headers(kind))
        assert low.get("user-agent") == profile.user_agent()
        assert "accept" in low and "accept-language" in low
        assert "not/a)brand" not in _blob(low)


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://www.tiktok.com/@creator/live", True),
        ("https://tiktok.com/", True),
        ("https://tikrec.com/api/room", False),
        ("https://tiktok.eulerstream.com/api/room", False),
        ("https://v16-default.tiktokcdn.com/video.flv", False),
    ],
)
def test_is_tiktok_host(fingerprint, url, expected):
    assert bool(fingerprint.is_tiktok_host(url)) is expected


# ---------------------------------------------------------------------------
# 2. Cookie / client-hint containment on third-party hosts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kind_attr,url",
    [
        ("KIND_API", "https://tikrec.com/api/room?id=1"),
        ("KIND_API", "https://tiktok.eulerstream.com/api/room?id=1"),
        ("KIND_MEDIA", "https://v16-default.tiktokcdn.com/video.flv"),
    ],
)
def test_third_party_headers_never_leak_cookies_hints_or_device(
    fake_client, fingerprint, kind_attr, url
):
    headers = fake_client.headers_for(getattr(fingerprint, kind_attr), url)
    blob = _blob(headers)
    for secret in FAKE_COOKIES.values():
        assert secret.lower() not in blob, (url, blob)
    assert "sec-ch-ua" not in blob, (url, blob)
    assert "x-device-id" not in blob, (url, blob)
    assert DEVICE_ID.lower() not in blob, (url, blob)


def test_tiktok_headers_keep_cookies_hints_and_device(fake_client, fingerprint):
    overrides = fake_client.headers_for(fingerprint.KIND_NAV, TIKTOK_URL)
    effective = {**dict(fake_client.headers), **dict(overrides)}
    blob = _blob(effective)
    assert "sec-ch-ua" in blob, blob
    assert "x-device-id" in blob and DEVICE_ID.lower() in blob, blob
    # Cookies may be materialised in the Cookie header or in the session jar.
    session_cookies = str(getattr(fake_client.req.cookies, "values", {})).lower()
    assert "secret_session" in blob or "secret_session" in session_cookies, blob


def test_client_exposes_profile_and_injected_pacer(fake_client, monkeypatch):
    assert fake_client.profile is not None
    assert hasattr(fake_client, "pacer")
    assert callable(fake_client.headers_for)
    assert callable(fake_client.pause)
    assert fake_client.req is not None
    assert fake_client.req_stream is not None
    assert fake_client.req_third_party is not None

    class SpyPacer:
        def next_gap(self, context="api"):
            return 0.25

    spy = SpyPacer()
    monkeypatch.setattr(hc, "is_termux", lambda: True, raising=False)
    client = hc.HttpClient(cookies=FAKE_COOKIES, device_id=DEVICE_ID, pacing=spy)
    assert client.pacer is spy
    assert client.pause("api") == 0.25


# ---------------------------------------------------------------------------
# 3. Retry-After parsing
# ---------------------------------------------------------------------------


def _retry_after(pacing, value, now):
    """Call retry_after_seconds with a fixed reference time.

    The contract only requires ``value``; implementations may expose the
    reference as a ``now=`` keyword (as the current one does) or read a
    module-level clock. Support both so the test targets the behaviour.
    """
    fn = pacing.retry_after_seconds
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        params = {}
    if "now" in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    ):
        return fn(value, now=now)
    with patch.object(pacing.time, "time", lambda: now):
        return fn(value)


def test_retry_after_seconds_parses_numbers_strings_and_http_dates(pacing):
    now = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc).timestamp()
    for value, expected in ((7, 7.0), ("7", 7.0), (7.5, 7.5), ("7.5", 7.5)):
        assert _retry_after(pacing, value, now) == pytest.approx(expected)

    later = datetime.fromtimestamp(now + 65, tz=timezone.utc)
    http_date = email.utils.format_datetime(later, usegmt=True)
    assert _retry_after(pacing, http_date, now) == pytest.approx(65.0)


def test_retry_after_seconds_rejects_garbage(pacing):
    now = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc).timestamp()
    for value in (None, "", "   ", "garbage", "not-a-date", "Sun, 99 Jan 2026 03:04:05 GMT"):
        assert _retry_after(pacing, value, now) is None


# ---------------------------------------------------------------------------
# 4. RequestPacer (injected clock / sleep / rng)
# ---------------------------------------------------------------------------


def _pacer(pacing, policy=None, seed=123, clock=None, sleep=None):
    return pacing.RequestPacer(
        policy if policy is not None else pacing.PacingPolicy(),
        clock=clock if clock is not None else FakeClock(),
        sleep=sleep if sleep is not None else SleepRecorder(),
        rng=random.Random(seed),
    )


def test_next_gap_respects_min_gap_and_jitter_and_never_sleeps(pacing):
    clock, sleep = FakeClock(), SleepRecorder()
    pacer = _pacer(pacing, clock=clock, sleep=sleep)
    pacer.next_gap("api")  # first call has no predecessor to space from
    gaps = []
    for _ in range(25):
        clock.advance(0.001)
        gaps.append(pacer.next_gap("api"))

    assert sleep.calls == [], "next_gap must be a pure calculation"
    assert all(0 <= g <= 1.2 + 1e-6 for g in gaps), gaps
    assert min(gaps) >= 0.5 - 0.002 - 1e-6, gaps
    assert max(gaps) - min(gaps) > 0.05, "jitter is not being applied"


def test_disabled_pacing_yields_zero_gaps(pacing):
    sleep = SleepRecorder()
    pacer = _pacer(pacing, pacing.PacingPolicy(enabled=False), sleep=sleep)
    assert pacer.next_gap("api") == 0.0
    assert pacer.next_gap("api") == 0.0
    pacer.wait_turn("api", sleep=sleep)
    assert sleep.calls == []


def test_wait_turn_sleeps_exactly_the_computed_gap(pacing):
    sleep = SleepRecorder()
    pacer = _pacer(pacing, sleep=sleep)
    with patch.object(pacer, "next_gap", return_value=0.75) as gap:
        pacer.wait_turn("api")
    gap.assert_called_once_with("api")
    assert sleep.calls == [pytest.approx(0.75)]


def test_next_delay_is_bounded_and_centered_on_base(pacing):
    pacer = _pacer(pacing, seed=7)
    values = [pacer.next_delay(10.0, "api") for _ in range(600)]
    assert all(3.0 <= v <= 25.0 for v in values), (min(values), max(values))
    assert statistics.mean(values) == pytest.approx(10.0, rel=0.3)


def test_adaptive_factor_rises_after_429_and_decays_after_clean_calls(pacing):
    pacer = _pacer(pacing)
    before = pacer.adaptive_factor()
    pacer.record_outcome("api", 429, 500)
    throttled = pacer.adaptive_factor()
    assert throttled > before, (before, throttled)

    for _ in range(40):
        pacer.record_outcome("api", 200, 100)
    assert pacer.adaptive_factor() < throttled


def test_retry_delay_honors_retry_after_and_clamps_to_cap(pacing):
    clock = FakeClock()
    policy = pacing.PacingPolicy(retry_after_cap_s=1800.0, respect_retry_after=True)
    pacer = _pacer(pacing, policy, clock=clock)

    delay = pacer.retry_delay(429, {"Retry-After": "5"}, attempt=1)
    assert delay == pytest.approx(5.0, abs=0.5)
    assert pacer.cooldown_remaining() == pytest.approx(5.0, abs=0.5)

    delay = pacer.retry_delay(503, {"retry-after": "99999"}, attempt=1)
    assert delay == pytest.approx(1800.0)
    assert delay <= 1800.0
    assert pacer.cooldown_remaining() <= 1800.0


def test_phase_offset_is_bounded_and_stable_across_instances(pacing):
    first = _pacer(pacing, seed=1)
    second = _pacer(pacing, seed=999)
    for key in ("creator", "room-42", ""):
        value = first.phase_offset(key)
        assert 0.0 <= value < 1.0
        assert second.phase_offset(key) == value


# ---------------------------------------------------------------------------
# 5. Metrics back-compatibility
# ---------------------------------------------------------------------------


def test_metrics_legacy_api_still_works_and_outcome_keys_are_added():
    request_metrics.reset()
    request_metrics.bump("room_info", 3)
    assert request_metrics.snapshot()["room_info"] == 3

    request_metrics.reset()
    assert "room_info" not in request_metrics.snapshot()

    record_outcome = getattr(request_metrics, "record_outcome", None)
    if record_outcome is None:
        pytest.skip("utils.request_metrics.record_outcome is pending integration")

    record_outcome("api", 200, 100)
    record_outcome("api", 429, 250, retry_after=1)
    snap = request_metrics.snapshot()
    expected_types = {
        "rate_limit_hits": int,
        "p95_latency_ms": int,
        "adaptive_factor": float,
        "outcome_count": int,
    }
    for key, kind in expected_types.items():
        assert key in snap, (key, snap)
        assert isinstance(snap[key], kind), (key, type(snap[key]))
    assert snap["outcome_count"] >= 2
    assert snap["rate_limit_hits"] >= 1
    assert 0 <= snap["p95_latency_ms"] <= 1000
    assert snap["adaptive_factor"] > 0


# ---------------------------------------------------------------------------
# 6. Non-API paths must not add pacing delay
# ---------------------------------------------------------------------------


def test_media_and_webhook_paths_never_call_pause():
    from core.tiktok_api import TikTokAPI
    from utils.notifier import send_webhook

    media_source = inspect.getsource(TikTokAPI.download_live_stream)
    webhook_source = inspect.getsource(send_webhook)
    for source in (media_source, webhook_source):
        assert ".pause(" not in source, source
        assert "wait_turn(" not in source, source
        assert "pacer" not in source, source

    class StubStream:
        def raise_for_status(self):
            pass

        def iter_content(self, chunk_size):
            return iter([b"chunk"])

        def close(self):
            pass

    stub = SimpleNamespace(
        _http_client_stream=SimpleNamespace(get=lambda *a, **k: StubStream())
    )
    with patch.object(
        hc.HttpClient,
        "pause",
        side_effect=AssertionError("media request was paced"),
        create=True,
    ) as pause:
        chunks = list(TikTokAPI.download_live_stream(stub, "https://cdn.example/flv"))
    assert chunks == [b"chunk"]
    pause.assert_not_called()


def test_static_sources_do_not_pace_media_or_webhook_sends():
    src_root = Path(__file__).resolve().parents[1] / "src"
    notifier_source = (src_root / "utils" / "notifier.py").read_text(encoding="utf-8")
    assert ".pause(" not in notifier_source
    assert "wait_turn(" not in notifier_source
