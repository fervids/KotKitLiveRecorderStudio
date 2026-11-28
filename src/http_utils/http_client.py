"""Outbound sessions built around one coherent Chrome 136 browser identity.

There is exactly one impersonated session for TikTok traffic, one plain
``requests`` session for CDN/media bytes (including the Termux fallback) and
one cookie-free session for third-party APIs. Per-request fetch metadata comes
from :class:`BrowserProfile`; the legacy ``.headers`` dict is kept only for
callers that still read it and is never applied wholesale to a session.
"""
from __future__ import annotations

import copy
import re
import secrets
import ssl
import threading
import time
from http.client import HTTPException

import requests

from http_utils.fingerprint import (
    BrowserProfile,
    KIND_NAV,
    KIND_XHR,
    is_tiktok_host,
)
from utils.enums import StatusCode
from utils.logger_manager import logger
from utils.utils import is_termux

try:  # keep partial integrations importable
    from http_utils.pacing import RequestPacer
except ImportError:  # pragma: no cover - only when pacing is not yet landed
    RequestPacer = None

# urllib3 and curl_cffi are optional at the type level: classify whatever is
# installed, and keep working if one of them is missing.
try:
    import urllib3.exceptions as _urllib3_exceptions
except ImportError:  # pragma: no cover - requests normally brings urllib3
    _urllib3_exceptions = None
try:
    from curl_cffi.requests import exceptions as _curl_exceptions
except ImportError:  # pragma: no cover - Termux fallback has no curl_cffi
    _curl_exceptions = None


_NON_TRANSIENT_REQUEST_ERRORS = tuple(
    cls
    for cls in (
        getattr(requests.exceptions, "InvalidURL", None),
        getattr(requests.exceptions, "InvalidSchema", None),
        getattr(requests.exceptions, "MissingSchema", None),
        getattr(requests.exceptions, "InvalidHeader", None),
        getattr(requests.exceptions, "URLRequired", None),
        getattr(requests.exceptions, "TooManyRedirects", None),
        getattr(_curl_exceptions, "InvalidURL", None),
        getattr(_curl_exceptions, "InvalidSchema", None),
        getattr(_curl_exceptions, "MissingSchema", None),
        getattr(_curl_exceptions, "InvalidHeader", None),
        getattr(_curl_exceptions, "ImpersonateError", None),
        getattr(_curl_exceptions, "SessionClosed", None),
    )
    if isinstance(cls, type)
)


def is_transient_transport_error(exc: BaseException | None) -> bool:
    """True for a retryable TLS/transport failure, including wrapped causes.

    Covers ``ssl.SSLError`` (the ``DECRYPTION_FAILED_OR_BAD_RECORD_MAC`` class),
    urllib3 protocol/read-timeout/max-retry errors, ``http.client`` errors and
    requests/curl_cffi request exceptions.  Exception chains are walked because
    one library routinely wraps another's SSL failure.  Plain ``OSError`` and
    caller-side errors (disk writes, cancelled generators) are deliberately
    *not* classified as transient.
    """
    seen: set[int] = set()
    current = exc
    depth = 0
    while current is not None and id(current) not in seen and depth < 16:
        seen.add(id(current))
        depth += 1
        if isinstance(current, (ssl.SSLError, HTTPException)):
            return True
        if isinstance(current, requests.exceptions.RequestException):
            if not isinstance(current, _NON_TRANSIENT_REQUEST_ERRORS):
                return True
        if _urllib3_exceptions is not None and isinstance(
            current,
            (
                _urllib3_exceptions.ProtocolError,
                _urllib3_exceptions.ReadTimeoutError,
                _urllib3_exceptions.MaxRetryError,
            ),
        ):
            return True
        if _curl_exceptions is not None and isinstance(
            current, _curl_exceptions.RequestException
        ):
            if not isinstance(current, _NON_TRANSIENT_REQUEST_ERRORS):
                return True
        current = getattr(current, "__cause__", None) or getattr(
            current, "__context__", None
        )
    return False


# A proxy probe is a diagnostic network call; never repeat it for every
# client. Entries are ``(usable, probed_at_monotonic)`` and expire so a proxy
# that comes back (or dies) is eventually noticed. The lock only guards the
# cache itself: the probe is deliberately performed outside it.
_PROXY_TTL_S = 300.0
_PROXY_RESULTS: dict[str, tuple[bool, float]] = {}
_PROXY_LOCK = threading.Lock()
# Per-proxy rendezvous: only one client probes a given proxy at a time.
_PROXY_INFLIGHT: dict[str, threading.Event] = {}
_PROXY_PROBE_WAIT = 15.0

_TIKTOK_COOKIE_DOMAIN = ".tiktok.com"

# Proxy URLs frequently embed credentials. Strip them from every message that
# can reach a log sink, including exception text from a failed probe.
_USERINFO_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)[^/@\s]+@")
_BARE_USERINFO_RE = re.compile(r"(?<![\w/])[\w.-]+:[\w.-]+@")


def _redact(text) -> str:
    """Remove ``user:pass@`` from a proxy URL or error message."""
    value = str(text or "")
    value = _USERINFO_RE.sub(r"\1***@", value)
    return _BARE_USERINFO_RE.sub("***@", value)


def reset_proxy_cache() -> None:
    """Forget all memoised proxy probes (also handy for tests/reconnects)."""
    with _PROXY_LOCK:
        _PROXY_RESULTS.clear()
        _PROXY_INFLIGHT.clear()


def reset_proxy_results() -> None:
    """Back-compatible alias for :func:`reset_proxy_cache`."""
    reset_proxy_cache()


class _TimedSession(requests.Session):
    """A plain ``requests`` session that really applies a default timeout.

    ``requests.Session`` has no ``.timeout`` attribute: setting one is a
    no-op, so media/third-party calls could hang forever. The timeout is
    injected at request time and an explicit per-call value always wins.
    """

    def __init__(self, timeout=None, **kwargs) -> None:
        if timeout is None:
            # A missing timeout would silently reintroduce infinite hangs.
            raise ValueError("Timed sessions require a finite default timeout")
        super().__init__(**kwargs)
        self._timeout = timeout

    def request(self, method, url, *args, **kwargs):
        kwargs.setdefault("timeout", self._timeout)
        return super().request(method, url, *args, **kwargs)


class _NoopPacer:
    """Fallback used only when the pacing module is unavailable."""

    @staticmethod
    def next_gap(context: str = "api") -> float:
        return 0.0


def _device_id() -> str:
    return str(
        secrets.randbelow(9_000_000_000_000_000_000) + 1_000_000_000_000_000_000
    )


class HttpClient:
    def __init__(
        self,
        proxy=None,
        cookies=None,
        device_id=None,
        profile=None,
        pacing=None,
        default_timeout=(10, 30),
    ) -> None:
        self.proxy = proxy
        self.cookies = cookies
        self.default_timeout = default_timeout
        self._closed = False

        if profile is None:
            profile = BrowserProfile(device_id=device_id or _device_id())
        elif device_id and str(getattr(profile, "device_id", "")) != str(device_id):
            # A profile may be shared between accounts: never mutate the
            # caller's object just to attach this client's device id.
            try:
                profile = copy.copy(profile)
            except Exception:  # pragma: no cover - unusual profile objects
                pass
            profile.device_id = str(device_id)
        self.profile = profile
        self.device_id = str(getattr(profile, "device_id", None) or device_id or _device_id())

        if pacing is not None:
            self.pacer = pacing
        elif RequestPacer is not None:
            try:
                self.pacer = RequestPacer()
            except Exception:  # pragma: no cover - defensive against partial landings
                self.pacer = _NoopPacer()
        else:
            self.pacer = _NoopPacer()

        # Back-compatibility: callers may still read .headers, but it is never
        # installed on a session (per-request overrides come from headers_for).
        self.headers = self.profile.full_headers(KIND_NAV)
        self.headers["X-Device-Id"] = self.device_id

        self.configure_session()

    # ------------------------------------------------------------------
    # Session setup
    # ------------------------------------------------------------------
    def configure_session(self, reprobe: bool = True) -> None:
        """(Re)build sessions. ``reprobe=False`` never performs network I/O."""
        self._closed = False
        self.req_stream = _TimedSession(timeout=self.default_timeout)

        # Third-party calls must not inherit TikTok cookies or client hints.
        self.req_third_party = _TimedSession(timeout=self.default_timeout)

        if is_termux():
            # curl_cffi is not supported there; the plain session is the
            # browser-like client's fallback.
            self.req = self.req_stream
        else:
            self.req = self._impersonated_session()
            # The impersonation template includes navigation-only fields.
            # Suppress them at session level so XHR/media overrides stay clean;
            # nav overrides re-add them for genuine same-site navigations.
            for key in ("Upgrade-Insecure-Requests", "Sec-Fetch-User"):
                try:
                    self.req.headers[key] = None
                except Exception:  # pragma: no cover - unusual header containers
                    pass

        # Domain-scoped cookies: requests/curl_cffi only send these to
        # tiktok.com and its subdomains, never to CDN or third-party hosts.
        for session in (self.req, self.req_stream):
            self._set_scoped_cookies(session, self.cookies)

        if reprobe:
            self.check_proxy()
        else:
            self._apply_cached_proxy()

    def _apply_cached_proxy(self) -> None:
        """Install the last known-good proxy without another probe request."""
        if not self.proxy:
            return
        with _PROXY_LOCK:
            cached = _PROXY_RESULTS.get(str(self.proxy))
        if not (cached and cached[0]):
            return
        proxies = {"http": str(self.proxy), "https": str(self.proxy)}
        for session in (self.req, self.req_stream, self.req_third_party):
            try:
                session.proxies.update(proxies)
            except Exception:  # pragma: no cover - defensive fake sessions
                pass

    def invalidate_sessions(self) -> None:
        """Drop poisoned pooled connections after a TLS/transport failure.

        Sessions are rebuilt with the same profile, cookie scoping, timeout and
        cached proxy decision; no proxy probe or pacing slot is consumed, so
        request frequency is never increased by recovery.
        """
        previous = (
            getattr(self, "req", None),
            getattr(self, "req_stream", None),
            getattr(self, "req_third_party", None),
        )
        self._closed = False
        self.configure_session(reprobe=False)
        seen: set[int] = set()
        for session in previous:
            if session is None or id(session) in seen:
                continue
            seen.add(id(session))
            try:
                session.close()
            except Exception:  # pragma: no cover - defensive fake sessions
                pass

    def _impersonated_session(self):
        """One native h2/TLS 1.3 curl session; flags can revert each choice."""
        from curl_cffi import Session

        kwargs = {
            "impersonate": self.profile.impersonate_target(),
            "timeout": self.default_timeout,
        }
        if not self.profile.http2_enabled:
            kwargs["http_version"] = "v1"

        tls = self.profile.tls_version
        if tls in ("1.2", "1.3"):
            from curl_cffi import CurlOpt, CurlSslVersion

            value = CurlSslVersion.TLSv1_2 if tls == "1.2" else CurlSslVersion.TLSv1_3
            kwargs["curl_options"] = {CurlOpt.SSLVERSION: value}
        # "auto" deliberately leaves the fingerprint's TLS settings untouched.
        return Session(**kwargs)

    @staticmethod
    def _set_scoped_cookies(session, cookies) -> None:
        if not cookies:
            return
        try:
            items = list(cookies.items())
        except AttributeError:  # e.g. a cookie jar without .items()
            try:
                items = [(c.name, c.value) for c in cookies]
            except Exception:
                return
        except Exception:
            return

        for name, value in items:
            try:
                session.cookies.set(
                    str(name),
                    str(value),
                    domain=_TIKTOK_COOKIE_DOMAIN,
                    path="/",
                )
            except (AttributeError, TypeError):
                # A jar that cannot store a domain/path would turn these into
                # domain-less cookies sent to *every* host (CDN + third
                # parties). Never fall back to ``cookies.update()`` here: if
                # scoping is impossible, dropping the cookie is the only safe
                # option.
                logger.debug(
                    "Skipping a cookie: session jar cannot store a "
                    "domain-scoped cookie"
                )

    # ------------------------------------------------------------------
    # Proxy diagnostics
    # ------------------------------------------------------------------
    @staticmethod
    def _probe_proxy(key: str) -> bool:
        """One diagnostic request; credentials are never written to logs."""
        logger.info("Testing %s...", _redact(key))
        proxies = {"http": key, "https": key}
        status = None
        try:
            response = requests.get(
                "https://ifconfig.me/ip", proxies=proxies, timeout=10
            )
            status = response.status_code
            usable = status == StatusCode.OK
        except Exception as exc:
            # A dead proxy must not prevent the app from starting; fall back
            # to a direct connection instead of crashing the constructor.
            logger.warning(
                "Proxy test failed (%s); continuing without proxy.", _redact(exc)
            )
            usable = False
        if status is not None and not usable:
            logger.warning(
                "Proxy test returned HTTP %s; continuing without proxy.", status
            )
        return bool(usable)

    def check_proxy(self):
        """Probe (and cache) a proxy, then install it on all sessions.

        The probe is a plain, one-off diagnostic request: no browser headers,
        no cookies.  Results are memoised by proxy string and *single-flight*:
        concurrent clients sharing a proxy wait for the one in-flight probe
        instead of each launching their own request.  A dead proxy never
        prevents startup.
        """
        if not self.proxy:
            return None

        key = str(self.proxy)
        now = time.monotonic()
        with _PROXY_LOCK:
            cached = _PROXY_RESULTS.get(key)
            fresh = cached is not None and now - cached[1] < _PROXY_TTL_S
            if fresh:
                usable = cached[0]
                waiter = None
                leader = False
            else:
                waiter = _PROXY_INFLIGHT.get(key)
                leader = waiter is None
                if leader:
                    waiter = threading.Event()
                    _PROXY_INFLIGHT[key] = waiter

        if not fresh:
            if leader:
                usable = False
                try:
                    usable = self._probe_proxy(key)
                finally:
                    with _PROXY_LOCK:
                        _PROXY_RESULTS[key] = (usable, time.monotonic())
                        done = _PROXY_INFLIGHT.pop(key, None)
                    if done is not None:
                        done.set()
            else:
                # Wait outside the lock so the probing thread can publish.
                waiter.wait(timeout=_PROXY_PROBE_WAIT)
                with _PROXY_LOCK:
                    latest = _PROXY_RESULTS.get(key)
                usable = bool(latest and latest[0])

        if usable:
            proxies = {"http": key, "https": key}
            for session in (self.req, self.req_stream, self.req_third_party):
                session.proxies.update(proxies)
            logger.info("Proxy set up successfully")
        return usable

    # ------------------------------------------------------------------
    # Per-request helpers
    # ------------------------------------------------------------------
    def headers_for(self, kind, url=None, referer=None) -> dict:
        headers = self.profile.headers_for(kind, url=url, referer=referer)
        # .headers is a compatibility view that is never installed on a
        # session, so the device hint has to travel with first-party requests
        # themselves. Keep it off media/third-party calls and hosts entirely.
        if kind in (KIND_NAV, KIND_XHR) and is_tiktok_host(url):
            headers = dict(headers)
            headers["X-Device-Id"] = self.device_id
        return headers

    def pause(self, context: str = "api") -> float:
        """Claim the next pacing slot and return its delay without sleeping.

        The slot is reserved atomically here (not re-recorded at decision
        time), so sequential pause/sleep/send pairs keep a real gap and
        concurrent callers cannot wake as a burst. Custom/injected pacers that
        only expose ``next_gap`` keep working via the fallback.
        """
        reserve = getattr(self.pacer, "reserve", None)
        if callable(reserve):
            try:
                return max(0.0, float(reserve(context)))
            except Exception:  # pragma: no cover - defensive for injected pacers
                pass
        try:
            return max(0.0, float(self.pacer.next_gap(context)))
        except Exception:  # pragma: no cover - defensive for injected pacers
            return 0.0

    def commit(self, context: str = "api", sent_at: float | None = None) -> None:
        """Re-anchor a reserved slot to when the request was actually sent."""
        commit = getattr(self.pacer, "commit", None)
        if callable(commit):
            try:
                commit(context, sent_at)
            except Exception:  # pragma: no cover - defensive for injected pacers
                pass

    def close(self) -> None:
        """Close all sessions once, even when they alias each other.

        Termux uses the plain session for ``req`` as well, and callers may
        call ``close()`` more than once.
        """
        if getattr(self, "_closed", False):
            return
        seen: set[int] = set()
        for session in (self.req, self.req_stream, self.req_third_party):
            if session is None:
                continue
            key = id(session)
            if key in seen:
                continue
            seen.add(key)
            try:
                session.close()
            except Exception:  # pragma: no cover - defensive for fake sessions
                pass
        self._closed = True

    def is_tiktok(self, url: str | None) -> bool:
        """Convenience for callers deciding whether to send device hints."""
        return bool(url and is_tiktok_host(url))
