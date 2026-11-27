"""Focused, offline regression tests for the http_utils fixes.

Standard library ``unittest`` only (as in ``test_http_humanize.py``): no real
network, deterministic clocks and injected sessions. Every test targets one
of the verified bugs in ``http_client``, ``pacing`` or ``fingerprint``.
"""
from __future__ import annotations

import math
import random
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from tests._path import *  # noqa: F401,F403  (adds src/ to sys.path)
import gui  # noqa: F401  (pin the package so root gui.py cannot shadow it)
import requests

from http_utils import fingerprint as fp
from http_utils import http_client as hc
from http_utils import pacing as pc


class FakeClock:
    def __init__(self, start: float = 1000.0):
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class Timer:
    def __init__(self):
        self.calls: list[float] = []

    def __call__(self, seconds):
        self.calls.append(seconds)


def make_pacer(policy=None, clock=None, sleep=None, seed=123):
    return pc.RequestPacer(
        policy if policy is not None else pc.PacingPolicy(),
        clock=clock if clock is not None else FakeClock(),
        sleep=sleep if sleep is not None else Timer(),
        rng=random.Random(seed),
    )


def make_client(**kwargs):
    """HttpClient with no proxy probe and no real I/O during construction."""
    kwargs.setdefault("cookies", {"sessionid": "SECRET"})
    with patch.object(hc, "is_termux", lambda: True, create=True):
        return hc.HttpClient(**kwargs)


class TimedSessionTests(unittest.TestCase):
    def test_default_timeout_is_injected_and_per_call_value_wins(self):
        session = hc._TimedSession(timeout=(10, 30))
        self.assertEqual(session._timeout, (10, 30))

        seen = []

        def fake_request(self, method, url, **kwargs):
            seen.append(kwargs.get("timeout"))
            return SimpleNamespace(status_code=200)

        with patch.object(requests.Session, "request", fake_request):
            session.get("https://example.com")
            session.get("https://example.com", timeout=(1, 2))
            session.post("https://example.com", timeout=0.5)

        self.assertEqual(seen, [(10, 30), (1, 2), 0.5])

    def test_both_plain_sessions_are_timed_and_share_default(self):
        client = make_client(default_timeout=(4, 9))
        for session in (client.req_stream, client.req_third_party):
            self.assertIsInstance(session, hc._TimedSession)
            self.assertEqual(session._timeout, (4, 9))
        # Termux aliases req to req_stream.
        self.assertIs(client.req, client.req_stream)


class ReservationTests(unittest.TestCase):
    def test_reserve_claims_distinct_slots_without_advancing_the_clock(self):
        clock = FakeClock()
        policy = pc.PacingPolicy(min_gap_ms=100, gap_jitter_ms=0)
        pacer = make_pacer(policy, clock=clock)

        delays = [pacer.reserve("api") for _ in range(4)]
        self.assertEqual(delays[0], 0.0)
        # Each caller claims a unique, later slot even though time is frozen.
        self.assertAlmostEqual(delays[1], 0.1)
        self.assertAlmostEqual(delays[2], 0.2)
        self.assertAlmostEqual(delays[3], 0.3)

        # Once the claimed slot has actually passed, no debt accumulates.
        clock.advance(0.3)
        self.assertAlmostEqual(pacer.reserve("api"), 0.1)

    def test_sequential_pause_sleep_send_never_yields_a_zero_gap(self):
        clock = FakeClock()
        pacer = make_pacer(
            pc.PacingPolicy(min_gap_ms=100, gap_jitter_ms=0), clock=clock
        )
        gaps = []
        for _ in range(5):
            delay = pacer.reserve("api")
            gaps.append(delay)
            clock.advance(delay)  # caller sleeps, then sends
        self.assertAlmostEqual(gaps[0], 0.0)
        self.assertTrue(all(g >= 0.1 - 1e-9 for g in gaps[1:]), gaps)

    def test_commit_reanchors_to_the_actual_send_time(self):
        clock = FakeClock()
        pacer = make_pacer(
            pc.PacingPolicy(min_gap_ms=100, gap_jitter_ms=0), clock=clock
        )
        self.assertEqual(pacer.reserve("api"), 0.0)
        # The request really went out later than the reserved slot; re-anchor
        # to that send time so the next slot is measured from it.
        pacer.commit("api", clock() + 0.4)
        self.assertAlmostEqual(pacer.reserve("api"), 0.5)

        client = make_client(pacing=pacer)
        with patch.object(pacer, "reserve", wraps=pacer.reserve) as reserve:
            client.pause("api")
            client.commit("api", clock())
        reserve.assert_called_once()

    def test_next_gap_anchors_to_request_time_after_a_real_sleep(self):
        clock = FakeClock()
        pacer = make_pacer(
            pc.PacingPolicy(min_gap_ms=100, gap_jitter_ms=0), clock=clock
        )
        first = pacer.next_gap("api")  # no predecessor
        second = pacer.next_gap("api")  # ~0.1
        clock.advance(second)  # caller slept, then sent
        third = pacer.next_gap("api")
        self.assertAlmostEqual(first, 0.0)
        self.assertAlmostEqual(second, 0.1)
        self.assertAlmostEqual(third, 0.1)  # old code returned ~0.0 here

    def test_concurrent_wait_turn_callers_get_distinct_wake_times(self):
        clock = FakeClock()
        pacer = make_pacer(
            pc.PacingPolicy(min_gap_ms=100, gap_jitter_ms=0), clock=clock
        )
        sleeps: list[float] = []
        barrier = threading.Barrier(3)

        def worker():
            barrier.wait()
            pacer.wait_turn("api", sleep=sleeps.append)

        threads = [threading.Thread(target=worker) for _ in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        # One caller goes first (no gap); the others queue behind it.
        self.assertEqual(len(sleeps), 2, sleeps)
        self.assertEqual(len(set(sleeps)), 2, sleeps)

    def test_client_commit_forwards_explicit_send_time_to_pacer(self):
        pacer = SimpleNamespace(commit=MagicMock())
        client = make_client(pacing=pacer)
        client.commit("api", 123.5)
        pacer.commit.assert_called_once_with("api", 123.5)
        client.commit("api")
        self.assertEqual(pacer.commit.call_count, 2)
        self.assertEqual(pacer.commit.call_args.args, ("api", None))

    def test_client_commit_is_noop_for_injected_pacers(self):
        pacer = SimpleNamespace(next_gap=lambda context="api": 0.0)
        client = make_client(pacing=pacer)
        client.commit("api")  # must not raise for a pacer without commit()
        client.commit("api", 12.0)

    def test_client_pause_prefers_reservation_over_legacy_next_gap(self):
        class Pacer:
            def reserve(self, context="api"):
                return 0.4

            def next_gap(self, context="api"):
                raise AssertionError("legacy next_gap should not be used")

        client = make_client(pacing=Pacer())
        self.assertAlmostEqual(client.pause("api"), 0.4)


class AdaptiveTests(unittest.TestCase):
    def test_slow_p95_penalty_is_charged_once_and_can_recover(self):
        pacer = make_pacer()
        pacer.record_outcome("api", 200, 6000)
        self.assertAlmostEqual(pacer.adaptive_factor(), 1.5)

        for _ in range(20):
            pacer.record_outcome("api", 200, 6000)
        # Old code multiplied by 1.5 on every call and saturated at 8.0.
        self.assertLess(pacer.adaptive_factor(), 2.0, pacer.adaptive_factor())

        for _ in range(40):
            pacer.record_outcome("api", 200, 50)
        self.assertAlmostEqual(pacer.adaptive_factor(), 1.0)


class FingerprintTests(unittest.TestCase):
    def test_malformed_port_never_raises(self):
        for url in ("https://example.com:notaport/x", "https://[::1"):
            with self.subTest(url=url):
                self.assertEqual(fp._origin(url), "")

    def test_chrome_prefix_with_space_is_stripped(self):
        profile = fp.BrowserProfile("chrome 136")
        self.assertIn("Chrome/136.0.7103.92", profile.user_agent())
        self.assertEqual(profile.version, "136")


class CooldownTests(unittest.TestCase):
    def test_cooldown_is_included_in_gap_reserve_and_next_delay(self):
        pacer = make_pacer()
        pacer._set_cooldown(5.0)
        self.assertGreaterEqual(pacer.next_gap("api"), 4.99)
        self.assertGreaterEqual(pacer.reserve("api"), 4.99)
        self.assertGreaterEqual(pacer.next_delay(1.0), 4.99)

    def test_record_outcome_caps_retry_after_cooldown(self):
        policy = pc.PacingPolicy(retry_after_cap_s=2.0)
        pacer = make_pacer(policy)
        pacer.record_outcome("api", 503, 10, retry_after=99999)
        self.assertLessEqual(pacer.cooldown_remaining(), 2.0 + 1e-9)

    def test_non_finite_inputs_never_overflow(self):
        pacer = make_pacer()
        for base in (float("inf"), float("-inf"), float("nan"), 1e308):
            with self.subTest(base=base):
                value = pacer.next_delay(base)
                self.assertTrue(math.isfinite(value), value)
                self.assertGreaterEqual(value, 0.0)

        pacer.policy.jitter_cv = float("inf")
        pacer.policy.jitter_min_s = float("nan")
        pacer.policy.jitter_max_s = float("inf")
        self.assertTrue(math.isfinite(pacer.next_delay(10.0)))


class CookieScopeTests(unittest.TestCase):
    def test_no_domainless_fallback_for_minimal_jars(self):
        class MinimalJar:
            def __init__(self):
                self.updated = []

            def update(self, mapping):
                self.updated.append(dict(mapping))

        jar = MinimalJar()
        session = SimpleNamespace(cookies=jar)
        hc.HttpClient._set_scoped_cookies(session, {"sessionid": "SECRET"})
        self.assertEqual(jar.updated, [], "domain-less cookie fallback returned")

    def test_real_jar_cookies_are_scoped_to_tiktok(self):
        client = make_client()
        cookies = list(client.req_stream.cookies)
        self.assertEqual(len(cookies), 1)
        self.assertEqual(cookies[0].domain, ".tiktok.com")
        self.assertEqual(cookies[0].path, "/")
        # Third-party session must stay cookie-free.
        self.assertEqual(list(client.req_third_party.cookies), [])


class ProxyCacheTests(unittest.TestCase):
    def test_cache_hit_ttl_and_reset(self):
        hc.reset_proxy_cache()
        self.addCleanup(hc.reset_proxy_cache)

        probes = []

        def fake_get(url, **kwargs):
            probes.append(url)
            return SimpleNamespace(status_code=200)

        now = [1000.0]
        with patch.object(hc.requests, "get", fake_get), patch.object(
            hc, "is_termux", lambda: True, create=True
        ), patch.object(hc.time, "monotonic", lambda: now[0]):
            client = make_client(proxy="http://proxy.local:8080")
            make_client(proxy="http://proxy.local:8080")
            self.assertEqual(len(probes), 1)
            self.assertTrue(client.check_proxy())

            now[0] += hc._PROXY_TTL_S + 1
            make_client(proxy="http://proxy.local:8080")
            self.assertEqual(len(probes), 2, "expired cache was not re-probed")

            hc.reset_proxy_cache()
            make_client(proxy="http://proxy.local:8080")
            self.assertEqual(len(probes), 3, "reset did not clear the cache")


class CloseTests(unittest.TestCase):
    def test_close_is_idempotent_and_does_not_double_close_aliases(self):
        client = make_client()

        class Session:
            def __init__(self):
                self.closed = 0

            def close(self):
                self.closed += 1

        first = Session()
        client.req = first
        client.req_stream = first  # Termux alias
        client.req_third_party = first
        client.close()
        client.close()
        self.assertEqual(first.closed, 1)

        second, third = Session(), Session()
        client.req = second
        client.req_stream = second
        client.req_third_party = third
        client._closed = False
        client.close()
        self.assertEqual(second.closed, 1)
        self.assertEqual(third.closed, 1)


if __name__ == "__main__":
    unittest.main()
