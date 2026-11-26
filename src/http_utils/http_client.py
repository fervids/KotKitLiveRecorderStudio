"""Outbound sessions built around one coherent Chrome 136 browser identity.

There is exactly one impersonated session for TikTok traffic, one plain
``requests`` session for CDN/media bytes (including the Termux fallback) and
one cookie-free session for third-party APIs. Per-request fetch metadata comes
from :class:`BrowserProfile`; the legacy ``.headers`` dict is kept only for
callers that still read it and is never applied wholesale to a session.
"""
from __future__ import annotations

import copy
import secrets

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


# A proxy probe is a diagnostic network call; never repeat it for every client.
_PROXY_RESULTS: dict[str, bool] = {}

_TIKTOK_COOKIE_DOMAIN = ".tiktok.com"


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
    def configure_session(self) -> None:
        self.req_stream = requests.Session()
        self.req_stream.timeout = self.default_timeout

        # Third-party calls must not inherit TikTok cookies or client hints.
        self.req_third_party = requests.Session()
        self.req_third_party.timeout = self.default_timeout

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

        self.check_proxy()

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
                # Minimal/fake cookie jars have only update(); still keep the
                # values available without attaching a global Cookie header.
                try:
                    session.cookies.update({str(name): str(value)})
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # Proxy diagnostics
    # ------------------------------------------------------------------
    def check_proxy(self):
        """Probe (and cache) a proxy, then install it on all sessions.

        The probe itself is a plain, one-off diagnostic request: it carries no
        browser headers and no cookies, and its result is memoised by proxy
        string so constructing two clients (as TikTokAPI does) probes once.
        A dead proxy never prevents startup.
        """
        if not self.proxy:
            return None

        if self.proxy in _PROXY_RESULTS:
            usable = _PROXY_RESULTS[self.proxy]
        else:
            logger.info(f"Testing {self.proxy}...")
            proxies = {"http": self.proxy, "https": self.proxy}
            status = None
            try:
                response = requests.get(
                    "https://ifconfig.me/ip", proxies=proxies, timeout=10
                )
                status = response.status_code
                usable = status == StatusCode.OK
            except Exception as e:
                # A dead proxy must not prevent the app from starting; fall back
                # to a direct connection instead of crashing the constructor.
                logger.warning(f"Proxy test failed ({e}); continuing without proxy.")
                usable = False
            if status is not None and not usable:
                logger.warning(
                    f"Proxy test returned HTTP {status}; continuing without proxy."
                )
            _PROXY_RESULTS[self.proxy] = usable

        if usable:
            proxies = {"http": self.proxy, "https": self.proxy}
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
        """Return the pacer's next gap without sleeping (caller waits)."""
        try:
            return float(self.pacer.next_gap(context))
        except Exception:  # pragma: no cover - defensive for injected pacers
            return 0.0

    def is_tiktok(self, url: str | None) -> bool:
        """Convenience for callers deciding whether to send device hints."""
        return bool(url and is_tiktok_host(url))
