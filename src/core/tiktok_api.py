import html
import json
import math
import random
import re
import secrets
import threading
import time
from urllib.parse import quote, urljoin, urlparse

from http_utils.http_client import HttpClient, is_transient_transport_error
from utils import request_metrics as _metrics
from utils.enums import StatusCode, TikTokError
from utils.logger_manager import logger
from utils.request_metrics import bump
from utils.custom_exceptions import (
    ArgsParseError,
    UserLiveError,
    TikTokRecorderError,
    LiveNotFound,
    TikRecUnavailableError,
)

try:
    import requests as _requests
except ImportError:  # pragma: no cover - requests is a hard dependency in practice
    _requests = None

# The polite-client modules are integrated alongside this file. Import them
# defensively so a partial checkout can still import and run this module.
try:
    from http_utils import fingerprint as _fingerprint
except ImportError:
    _fingerprint = None
try:
    from http_utils import pacing as _pacing
except ImportError:
    _pacing = None
try:
    from utils.request_metrics import record_outcome as _record_metrics
except ImportError:
    _record_metrics = None

_BrowserProfile = getattr(_fingerprint, "BrowserProfile", None)
_RequestPacer = getattr(_pacing, "RequestPacer", None)

KIND_NAV = getattr(_fingerprint, "KIND_NAV", "web_navigation")
KIND_XHR = getattr(_fingerprint, "KIND_XHR", "web_xhr")
KIND_MEDIA = getattr(_fingerprint, "KIND_MEDIA", "web_media")
KIND_API = getattr(_fingerprint, "KIND_API", "third_party_api")

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36"
)

# One pacer is shared by every TikTokAPI instance in the process so independent
# recorders cannot each open their own gap. Profiles stay per-instance because
# HttpClient keeps their device id in sync with the owning session.
_DEFAULT_LOCK = threading.Lock()
_DEFAULT_PACER = None

_RETRY_STATUSES = frozenset({403, 429, 503})
# All genuine redirects (302 alone misses 301/303/307/308 short links).
_REDIRECT_STATUSES = frozenset({300, 301, 302, 303, 307, 308})

# Bounded recovery for TLS/transport failures in the streaming download. A
# retry is only attempted before the first byte is yielded: a live CDN stream
# restarted mid-file would duplicate bytes already sent to the recorder.
_DOWNLOAD_TLS_RETRIES = 2
_DOWNLOAD_RETRY_BASE_S = 0.25
_DOWNLOAD_RETRY_MAX_S = 1.0

# A redirect is only a country/login gate when it actually points at one of
# these path/host segments. Bare URL normalisation (``/live`` -> ``/live/`` via
# 308) must not look like a block to callers.
_GATE_SEGMENTS = frozenset(
    {
        "login", "passport", "signup", "signin", "sign-in", "auth",
        "authenticate", "challenge", "captcha", "verify", "verification",
        "region", "restricted", "blocked", "unavailable",
    }
)
_GATE_QUERY_MARKERS = (
    "login", "challenge", "captcha", "verify", "region_block",
    "country_block", "access_denied",
)

_REGION_TZ = {
    "US": "America/New_York",
    "IT": "Europe/Rome",
    "GB": "Europe/London",
    "DE": "Europe/Berlin",
    "FR": "Europe/Paris",
    "ES": "Europe/Madrid",
    "JP": "Asia/Tokyo",
    "CH": "Europe/Zurich",
}


class InvalidRedirectError(LiveNotFound, ArgsParseError):
    """A 3xx response whose Location is missing, looped, or unusable."""


class RateLimitedError(TikTokRecorderError):
    """A request stayed rate-limited after its single bounded retry."""

    def __init__(self, message, status=None, retry_after=None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


def _default_profile(device_id=None):
    if _BrowserProfile is None:
        return None
    kwargs = {
        "version": "136",
        "locale": "en-US",
        "impersonate": "chrome136",
        "http2_enabled": True,
        "tls_version": "auto",
    }
    if device_id:
        kwargs["device_id"] = str(device_id)
    try:
        return _BrowserProfile(**kwargs)
    except TypeError:
        try:
            return _BrowserProfile()
        except Exception:
            return None
    except Exception:
        return None


def _default_pacer():
    global _DEFAULT_PACER
    if _RequestPacer is None:
        return None
    with _DEFAULT_LOCK:
        if _DEFAULT_PACER is None:
            try:
                # One pacer owns AIMD; metrics observe it through the hook
                # instead of recomputing a second factor.
                _DEFAULT_PACER = _RequestPacer(on_outcome=_record_metrics)
            except TypeError:  # older pacer without the hook keyword
                try:
                    _DEFAULT_PACER = _RequestPacer()
                except Exception:
                    return None
            except Exception:
                return None
        pacer = _DEFAULT_PACER
    factor = getattr(pacer, "adaptive_factor", None)
    if callable(factor):
        try:
            _metrics.bind_factor_provider(factor)
        except Exception:
            pass
    return pacer


def _normalise_timeout(value, fallback=(10.0, 30.0)) -> tuple[float, float]:
    """Coerce a configured timeout to a positive finite ``(connect, read)`` pair.

    A bare number applies to both phases; malformed values fall back to the
    historical defaults so a bad setting can never disable timeouts.
    """
    if value is None:
        return tuple(fallback)
    pair = value if isinstance(value, (tuple, list)) and len(value) == 2 else (value, value)
    try:
        connect, read = float(pair[0]), float(pair[1])
    except (TypeError, ValueError, OverflowError):
        return tuple(fallback)
    if not all(math.isfinite(v) and v > 0 for v in (connect, read)):
        return tuple(fallback)
    return min(connect, 300.0), min(read, 3600.0)


def _safe_level(value) -> int:
    """TikTok sometimes sends non-numeric quality levels; never crash sorting."""
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


class TikTokAPI:
    def __init__(
        self,
        proxy,
        cookies,
        device_id=None,
        use_tikrec: bool = True,
        profile=None,
        pacing=None,
        default_timeout=None,
    ):
        self.use_tikrec = bool(use_tikrec)
        self.BASE_URL = "https://www.tiktok.com"
        self.WEBCAST_URL = "https://webcast.tiktok.com"
        self.API_URL = "https://www.tiktok.com/api-live/user/room/"
        self.EULER_API = "https://tiktok.eulerstream.com"
        self.TIKREC_API = "https://tikrec.com"

        self.device_id = str(device_id or secrets.randbelow(9_000_000_000_000_000_000) + 1_000_000_000_000_000_000)
        self.cookies = cookies
        self.profile = profile or _default_profile(self.device_id)
        self.pacer = pacing or _default_pacer()
        self._shutdown_event = threading.Event()
        # Request-timeout setting (request_timeout_s) is threaded through here.
        # Streaming keeps generous floors so a configured short API timeout
        # cannot break slow CDN downloads.
        self.default_timeout = _normalise_timeout(default_timeout)
        self.stream_timeout = (
            max(10.0, self.default_timeout[0]),
            max(30.0, self.default_timeout[1]),
        )

        # A single HttpClient owns every session: two clients meant two proxy
        # probes and two unrelated cookie jars for the same identity.
        client_kwargs = {
            "proxy": proxy,
            "cookies": cookies,
            "device_id": self.device_id,
            "default_timeout": self.default_timeout,
        }
        if self.profile is not None:
            client_kwargs["profile"] = self.profile
        if self.pacer is not None:
            client_kwargs["pacing"] = self.pacer
        try:
            self._shared_client = HttpClient(**client_kwargs)
        except TypeError:
            # Older HttpClient builds only understand the original three args.
            self._shared_client = HttpClient(proxy, cookies, self.device_id)

        self.http_client = self._shared_client.req
        self._http_client_stream = (
            getattr(self._shared_client, "req_stream", None)
            or (_requests if _requests is not None else self.http_client)
        )
        self.headers = getattr(self._shared_client, "headers", None) or {}
        self.profile = self.profile or getattr(self._shared_client, "profile", None)
        self.pacer = self.pacer or getattr(self._shared_client, "pacer", None)

        # One pacer is the single source of truth for AIMD. Bind its factor to
        # the metrics facade so /api/request-stats displays the real value, and
        # route outcomes through its hook so they are not recorded twice.
        self._metrics_via_pacer = False
        pacer = self.pacer
        if pacer is not None:
            setter = getattr(pacer, "set_outcome_hook", None)
            if callable(setter) and _record_metrics is not None:
                try:
                    setter(_record_metrics)
                    self._metrics_via_pacer = True
                except Exception:
                    self._metrics_via_pacer = False
            factor = getattr(pacer, "adaptive_factor", None)
            if callable(factor):
                try:
                    _metrics.bind_factor_provider(factor)
                except Exception:
                    pass

        # Third-party signers get a cookie-free session with no X-Device-Id.
        self._http_client_third_party = getattr(
            self._shared_client, "req_third_party", None
        )
        if self._http_client_third_party is None and _requests is not None:
            try:
                self._http_client_third_party = _requests.Session()
                proxies = getattr(self.http_client, "proxies", None)
                if proxies:
                    self._http_client_third_party.proxies.update(proxies)
            except Exception:
                self._http_client_third_party = self.http_client
        if self._http_client_third_party is None:
            self._http_client_third_party = self.http_client

    # ------------------------------------------------------------------
    # Polite request plumbing (browser/API requests only; media is exempt)
    # ------------------------------------------------------------------
    def shutdown(self):
        """Interrupt any in-progress pacing wait."""
        self._shutdown_event.set()

    def close(self):
        """Stop pacing waits and release the sessions owned by this API."""
        self.shutdown()
        client = getattr(self, "_shared_client", None)
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception as e:
                # Closing is best-effort: older clients may not support it.
                logger.warning(f"Failed to close HTTP client: {e}")

    @staticmethod
    def _is_redirect(status) -> bool:
        """True for any HTTP 3xx redirect (304 is not a redirect)."""
        try:
            status = int(status)
        except (TypeError, ValueError):
            return False
        return status in _REDIRECT_STATUSES or (300 <= status < 400 and status != 304)

    def _sleep(self, seconds):
        try:
            seconds = float(seconds or 0)
        except (TypeError, ValueError):
            return
        if seconds <= 0:
            return
        event = getattr(self, "_shutdown_event", None)
        if event is not None and hasattr(event, "wait"):
            event.wait(seconds)
        else:
            time.sleep(seconds)

    def _refresh_http_sessions(self) -> bool:
        """Replace poisoned pooled connections after a TLS/transport failure.

        The owning :class:`HttpClient` keeps proxy, cookie, identity and pacer
        state, so a rebuild touches none of them and consumes no pacing slot.
        Returns False when no shared client is available (injected fakes).
        """
        client = getattr(self, "_shared_client", None)
        invalidate = getattr(client, "invalidate_sessions", None)
        if not callable(invalidate):
            return False
        try:
            invalidate()
        except Exception:
            return False
        self.http_client = getattr(client, "req", self.http_client)
        self._http_client_stream = (
            getattr(client, "req_stream", None) or self._http_client_stream
        )
        self._http_client_third_party = (
            getattr(client, "req_third_party", None) or self._http_client_third_party
        )
        self.headers = getattr(client, "headers", None) or self.headers
        return True

    def _wait_for_gap(self, context="api"):
        client = getattr(self, "_shared_client", None)
        pause = getattr(client, "pause", None)
        delay = None
        if callable(pause):
            try:
                delay = pause(context)
            except Exception:
                delay = None
        if delay is None:
            pacer = getattr(self, "pacer", None)
            next_gap = getattr(pacer, "next_gap", None)
            if callable(next_gap):
                try:
                    delay = next_gap(context)
                except Exception:
                    delay = 0
        self._sleep(delay)
        # The slot was claimed atomically in pause(); re-anchor it to when the
        # request actually goes out so the next caller measures its gap from
        # the send time instead of the earlier decision time. Defensive so
        # injected clients/pacers without commit() keep working unchanged.
        commit = getattr(client, "commit", None)
        if callable(commit):
            try:
                commit(context)
            except Exception:
                pass

    @staticmethod
    def _retry_after_header(response):
        headers = getattr(response, "headers", None) or {}
        try:
            return headers.get("Retry-After") or headers.get("retry-after")
        except Exception:
            return None

    def _retry_delay(self, status, response, attempt):
        pacer = getattr(self, "pacer", None)
        retry_delay = getattr(pacer, "retry_delay", None)
        if not callable(retry_delay):
            return 0
        try:
            return retry_delay(
                status, getattr(response, "headers", None) or {}, attempt
            )
        except Exception:
            return 0

    def _record_outcome(self, kind, status, latency, response=None):
        """Record one outcome; both pacer and metrics work in milliseconds."""
        retry_after = self._retry_after_header(response)
        latency_ms = latency * 1000.0
        pacer = getattr(self, "pacer", None)
        record = getattr(pacer, "record_outcome", None)
        if callable(record):
            try:
                record(kind, status, latency_ms, retry_after)
            except TypeError:
                try:
                    record(kind, status, latency_ms)
                except Exception:
                    pass
            except Exception:
                pass
        # When the pacer owns the metrics hook, its record_outcome() already
        # fed the counters; calling the facade again would double-count.
        if _record_metrics is not None and not getattr(self, "_metrics_via_pacer", False):
            try:
                _record_metrics(kind, status, latency_ms, retry_after)
            except TypeError:
                try:
                    _record_metrics(kind, status, latency_ms)
                except Exception:
                    pass
            except Exception:
                pass

    def browser_identity(self) -> dict:
        """Single source of truth for UA/version/locale used in query params."""
        profile = getattr(self, "profile", None)
        ua = None
        if profile is not None:
            user_agent = getattr(profile, "user_agent", None)
            if callable(user_agent):
                try:
                    ua = user_agent()
                except Exception:
                    ua = None
            elif isinstance(user_agent, str):
                ua = user_agent
            ua = (
                ua
                or getattr(profile, "ua", None)
                or getattr(profile, "user_agent_str", None)
            )
        ua = ua or DEFAULT_UA
        version = getattr(profile, "version", None) if profile is not None else None
        match = re.search(r"(?:Chrome|CriOS)/(\d+(?:\.\d+)*)", ua)
        if not version:
            version = match.group(1) if match else "136.0.0.0"
        locale = getattr(profile, "locale", None) if profile is not None else None
        locale = locale or "en-US"
        parts = str(locale).replace("_", "-").split("-")
        language = parts[0].lower() if parts and parts[0] else "en"
        region = parts[-1].upper() if len(parts) > 1 and parts[-1] else "US"
        platform = (
            "Win32"
            if "Windows" in ua
            else ("Linux x86_64" if "Linux" in ua else "Win32")
        )
        return {
            "ua": ua,
            "version": str(version),
            "locale": locale,
            "language": language,
            "region": region,
            "platform": platform,
            "os": "windows" if platform == "Win32" else "linux",
            "device_id": self.device_id,
        }

    def _has_cookies(self) -> bool:
        for source in (getattr(self, "cookies", None),):
            if source:
                return True
        cookies = getattr(getattr(self, "http_client", None), "cookies", None)
        if cookies:
            try:
                return len(cookies) > 0
            except TypeError:
                return True
        return False

    def _fallback_headers(self, kind, url=None, referer=None):
        identity = self.browser_identity()
        headers = {
            "User-Agent": identity["ua"],
            "Accept-Language": identity["locale"],
        }
        if kind == KIND_API or kind == KIND_XHR:
            headers["Accept"] = "application/json, text/plain, */*"
            headers["Sec-Fetch-Site"] = "same-site"
            headers["Sec-Fetch-Mode"] = "cors"
            headers["Sec-Fetch-Dest"] = "empty"
        else:
            headers["Accept"] = (
                "text/html,application/xhtml+xml,application/xml;q=0.9,"
                "image/avif,image/webp,*/*;q=0.8"
            )
            headers["Sec-Fetch-Site"] = "none"
            headers["Sec-Fetch-Mode"] = "navigate"
            headers["Sec-Fetch-Dest"] = "document"
        if referer or url:
            headers["Referer"] = referer or "https://www.tiktok.com/"
        return headers

    def _headers_for(self, kind, url=None, referer=None):
        for source in (
            getattr(self, "http_client", None),
            getattr(self, "_shared_client", None),
            getattr(self, "profile", None),
        ):
            headers_for = getattr(source, "headers_for", None)
            if not callable(headers_for):
                continue
            try:
                headers = headers_for(kind, url, referer)
            except TypeError:
                try:
                    headers = headers_for(kind, url=url, referer=referer)
                except Exception:
                    continue
            except Exception:
                continue
            if isinstance(headers, dict):
                return dict(headers)
        return self._fallback_headers(kind, url, referer)

    def _get_browser(self, url, kind=KIND_XHR, referer=None, retry=True, **kwargs):
        """Paced, measured GET for TikTok first-party browser/API endpoints."""
        headers = self._headers_for(kind, url, referer)
        self._wait_for_gap("api")
        attempt = 0
        while True:
            started = time.monotonic()
            response = None
            try:
                response = self.http_client.get(url, headers=headers, **kwargs)
                status = getattr(response, "status_code", None)
                if status is None:
                    # Lightweight test doubles omit status_code (implicit 200).
                    status = StatusCode.OK
            except Exception as exc:
                self._record_outcome(kind, 0, time.monotonic() - started, None)
                if is_transient_transport_error(exc):
                    self._refresh_http_sessions()
                raise
            self._record_outcome(kind, status, time.monotonic() - started, response)
            if status >= 400:
                logger.warning(
                    f"[!] {kind} request returned HTTP {status}: {str(url)[:120]}"
                )
            if status in _RETRY_STATUSES and retry and attempt == 0:
                delay = self._retry_delay(status, response, attempt)
                if delay > 0:
                    self._sleep(delay)
                attempt += 1
                continue
            if status in (429, 503) and attempt:
                raise RateLimitedError(
                    f"TikTok rate-limited the request (HTTP {status}).",
                    status=status,
                    retry_after=self._retry_after_header(response),
                )
            return response

    def _get_third_party(self, url, extra_headers=None, **kwargs):
        """Paced, measured GET for cookie-free third-party signer services."""
        headers = self._headers_for(KIND_API, url)
        # Signer services must never see the TikTok identity or cookies.
        for key in list(headers):
            if key.lower() in ("x-device-id", "cookie", "set-cookie"):
                headers.pop(key, None)
        if extra_headers:
            headers.update(extra_headers)
        self._wait_for_gap("api")
        started = time.monotonic()
        try:
            response = self._http_client_third_party.get(
                url, headers=headers, **kwargs
            )
        except Exception as exc:
            self._record_outcome(KIND_API, 0, time.monotonic() - started, None)
            if is_transient_transport_error(exc):
                self._refresh_http_sessions()
            raise
        status = getattr(response, "status_code", None)
        if status is None:
            status = StatusCode.OK
        self._record_outcome(KIND_API, status, time.monotonic() - started, response)
        if status >= 400:
            logger.warning(
                f"[!] third-party signer returned HTTP {status}: {str(url)[:120]}"
            )
        return response

    def _identity_query(self, query: str) -> str:
        """Replace only browser-identity fields in a hardcoded signed query."""
        identity = self.browser_identity()
        ua = quote(identity["ua"], safe="")
        platform = quote(identity["platform"], safe="")
        region = identity["region"]
        replacements = (
            ("app_language=it-IT", f"app_language={identity['locale']}"),
            ("browser_language=it-IT", f"browser_language={identity['locale']}"),
            ("browser_platform=Linux%20x86_64", f"browser_platform={platform}"),
            (
                "browser_version=5.0%20%28X11%3B%20Linux%20x86_64%29%20"
                "AppleWebKit%2F537.36%20%28KHTML%2C%20like%20Gecko%29%20"
                "Chrome%2F140.0.0.0%20Safari%2F537.36",
                f"browser_version={ua}",
            ),
            ("os=linux", f"os={identity['os']}"),
            ("priority_region=IT", f"priority_region={region}"),
            ("region=IT", f"region={region}"),
            ("webcast_language=it-IT", f"webcast_language={identity['locale']}"),
            (
                "tz_name=Europe%2FRome",
                "tz_name=" + quote(_REGION_TZ.get(region, "Europe/Rome"), safe=""),
            ),
        )
        for old, new in replacements:
            query = query.replace(old, new)
        # Signed tokens (msToken/verifyFp/WebIdLastTime/odinId/X-Bogus) and all
        # other signature material are deliberately left untouched.
        return query

    def _is_authenticated(self) -> bool:
        response = self._get_browser(f"{self.BASE_URL}/foryou", KIND_NAV)
        response.raise_for_status()

        content = response.text
        return "login-title" not in content

    @staticmethod
    def _redirect_is_gate(target: str) -> bool:
        """True when a redirect destination is a login/CAPTCHA/region gate."""
        parsed = urlparse(target)
        host_parts = re.split(r"[.\-_]", (parsed.hostname or "").lower())
        path_parts = re.split(r"[/.\-_]+", parsed.path.lower())
        # ``/@username/live`` is an ordinary profile URL, not a gate even if
        # the username happens to contain a marker word.
        path_parts = [part for part in path_parts if part and not part.startswith("@")]
        if any(part in _GATE_SEGMENTS for part in host_parts + path_parts):
            return True
        query = parsed.query.lower()
        return any(marker in query for marker in _GATE_QUERY_MARKERS)

    def is_country_blacklisted(self) -> bool:
        """Check whether the LIVE page is behind a login/CAPTCHA/region gate.

        A bare 3xx is not a block: TikTok routinely normalises ``/live`` to
        ``/live/`` with a 308. Follow benign same-host redirects and flag only
        destinations that actually look like a gate, so a harmless
        normalisation cannot abort a recording run.
        """
        return self._is_gated_redirect(f"{self.BASE_URL}/live", 0)

    def _is_gated_redirect(self, url: str, depth: int) -> bool:
        response = self._get_browser(url, KIND_NAV, allow_redirects=False)
        if not self._is_redirect(getattr(response, "status_code", None)):
            return False

        headers = getattr(response, "headers", None) or {}
        try:
            location = headers.get("Location") or headers.get("location") or ""
        except Exception:
            location = ""
        if not isinstance(location, str) or not location.strip():
            # A Location-less 3xx cannot be identified as a gate.
            return False

        # Relative Locations resolve against the URL that produced them.
        target = urljoin(url, location.strip())
        if self._redirect_is_gate(target):
            return True
        parsed = urlparse(target)
        host = (parsed.hostname or "").lower()
        request_host = (urlparse(url).hostname or "").lower()
        if (
            depth >= 3
            or target == url
            or "tiktok.com" not in host
            or host != request_host
        ):
            # Off-site, looping or unknown destinations are not a provable
            # country gate; never abort the run on them.
            return False
        # Benign same-host normalisation: judge the destination, not the 3xx.
        return self._is_gated_redirect(target, depth + 1)

    @staticmethod
    def parse_room_streams(data: dict) -> list[dict]:
        """Parse quality-labelled stream URLs out of a room/info payload.

        Pure function (no I/O) so callers can reuse one payload for live state,
        metadata and playback URLs. Returns dicts of {label, url, format,
        level}, best-first, with FLV ahead of HLS because it starts sooner.
        """
        out: list[dict] = []
        seen: set[str] = set()

        def add(label, url, fmt, level=0):
            if not url or not isinstance(url, str) or url in seen:
                return
            seen.add(url)
            out.append(
                {
                    "label": label or "Stream",
                    "url": url,
                    "format": fmt,
                    "level": level,
                }
            )

        try:
            room = (data or {}).get("data") or {}
            stream_url = room.get("stream_url") or {}
            sdk = (stream_url.get("live_core_sdk_data") or {}).get("pull_data") or {}
            raw = sdk.get("stream_data")
            qualities = ((sdk.get("options") or {}).get("qualities")) or []
            level_map = {q.get("sdk_key"): q for q in qualities if isinstance(q, dict)}

            if raw:
                try:
                    sd = json.loads(raw).get("data", {})
                except Exception:
                    sd = {}
                ordered = sorted(
                    sd.keys(),
                    key=lambda k: _safe_level((level_map.get(k) or {}).get("level", -1)),
                    reverse=True,
                )
                for key in ordered:
                    meta = level_map.get(key) or {}
                    entry = sd.get(key) or {}
                    main = entry.get("main") or {}
                    label = meta.get("name") or meta.get("sdk_key") or key
                    lvl = meta.get("level", 0) or 0
                    add(label, main.get("flv"), "flv", lvl)
                    add(label, main.get("hls") or main.get("m3u8"), "hls", lvl)

            # Iterate every key: TikTok keeps adding quality labels and the
            # CDN probe tries all of them, so the parser must agree.
            flv_pull = stream_url.get("flv_pull_url") or {}
            if isinstance(flv_pull, dict):
                for key, url in flv_pull.items():
                    add(key, url, "flv")
            elif isinstance(flv_pull, str):
                add("FLV", flv_pull, "flv")
            add("HLS", stream_url.get("hls_pull_url"), "hls")

            rtmp_pull = stream_url.get("rtmp_pull_url")
            if isinstance(rtmp_pull, dict):
                for key, url in rtmp_pull.items():
                    add(key, url, "rtmp")
            elif isinstance(rtmp_pull, str):
                add("RTMP", rtmp_pull, "rtmp")
        except Exception:
            pass

        out.sort(key=lambda s: (s["format"] != "flv", -_safe_level(s.get("level"))))
        return out

    def _room_info_payload(self, room_id: str) -> dict:
        """Fetch the room/info payload once (the single source of live state)."""
        bump("room_info")
        response = self._get_browser(
            f"{self.WEBCAST_URL}/webcast/room/info/?aid=1988&room_id={room_id}",
            KIND_XHR,
        )
        return response.json()

    def check_alive_batch(self, room_ids: list[str], chunk_size: int = 50) -> set[str]:
        """Check many rooms for liveness in one request per chunk.

        Used as a cheap gate before fetching full room info for each account.
        """
        alive: set[str] = set()
        identity = self.browser_identity()
        region = identity["region"] if getattr(self, "profile", None) else "CH"
        user_is_login = "true" if self._has_cookies() else "false"
        for start in range(0, len(room_ids), chunk_size):
            chunk = room_ids[start:start + chunk_size]
            try:
                bump("check_alive_batch")
                data = self._get_browser(
                    f"{self.WEBCAST_URL}/webcast/room/check_alive/"
                    f"?aid=1988&region={region}&room_ids={','.join(chunk)}"
                    f"&user_is_login={user_is_login}",
                    KIND_XHR,
                ).json()
            except Exception:
                # This is a cheap best-effort gate: never fail the batch.
                continue
            entries = data.get("data") if isinstance(data, dict) else None
            if not isinstance(entries, list):
                continue
            for index, entry in enumerate(entries):
                if not isinstance(entry, dict) or not entry.get("alive"):
                    continue
                room_id = str(
                    entry.get("room_id")
                    or entry.get("roomId")
                    or entry.get("id")
                    or ""
                )
                if not room_id and len(entries) == len(chunk):
                    # Some responses omit the id but preserve request order.
                    room_id = chunk[index]
                if room_id:
                    alive.add(room_id)
        return alive

    def resolve_stream(
        self, room_id: str, user: str | None = None
    ) -> tuple[bool, dict, list[dict]]:
        """Resolve live state, payload and stream URLs in one pass.

        Uses a single room/info request in the normal case. The restricted-room
        (4003110) branch keeps the page/CDN fallback, which may add one probe.
        """
        if not room_id:
            return False, {}, []

        # room/info alone is authoritative: status_code + status + stream URLs.
        # Dropping the separate check_alive call halves every full check.
        try:
            payload = self._room_info_payload(room_id)
        except Exception:
            return False, {}, []
        if not isinstance(payload, dict):
            return False, {}, []

        status_code = payload.get("status_code", 0)
        streams = self.parse_room_streams(payload)
        room_data = payload.get("data") or {}
        owner = room_data.get("owner") or {}

        if status_code == 4003110:
            # 4003110 can mean a restricted room or a stale room id. The
            # check_alive gate alone is not enough to keep ended streams live.
            if streams and self._has_playable_stream_from_page(payload):
                return True, payload, streams
            page_user = owner.get("display_id") or owner.get("unique_id") or user
            if not streams:
                # A restricted room often exposes no URLs at all in its payload.
                # Recover one from the creator's public LIVE page before giving up.
                if not page_user:
                    return False, payload, []
                fallback_url = self._get_stream_url_from_page(page_user)
                if not fallback_url:
                    return False, payload, []
                fmt = "hls" if ".m3u8" in fallback_url.lower() else "flv"
                streams = [
                    {
                        "label": "Live page",
                        "url": fallback_url,
                        "format": fmt,
                        "level": 0,
                    }
                ]
                return True, payload, streams
            page_room_id = self._get_room_id_from_live_page(page_user) if page_user else None
            return bool(page_room_id and str(page_room_id) == str(room_id)), payload, streams

        if status_code != 0:
            return False, payload, []
        room_status = room_data.get("status")
        if room_status is not None and str(room_status) != "2":
            return False, payload, []
        if not streams:
            return False, payload, []
        return True, payload, streams

    def is_room_alive(self, room_id: str) -> bool:
        """Check whether the user is live (thin wrapper around resolve_stream)."""
        if not room_id:
            raise UserLiveError(TikTokError.USER_NOT_CURRENTLY_LIVE)
        return self.resolve_stream(room_id)[0]

    def _has_playable_stream_from_page(self, room_info: dict) -> bool:
        """Check whether a restricted room response still exposes stream data."""
        room_data = room_info.get("data") or {}
        stream_url = room_data.get("stream_url") or {}
        sdk = (stream_url.get("live_core_sdk_data") or {}).get("pull_data") or {}
        return self._has_playable_stream_from_room_data(
            stream_url, sdk.get("stream_data")
        )

    def _has_playable_stream_from_room_data(
        self, stream_url: dict, sdk_stream_data: str | None
    ) -> bool:
        """Probe one current CDN URL so stale room metadata is not considered live."""
        bump("cdn_probe")
        candidates: list[str] = []
        if sdk_stream_data:
            try:
                sdk_data = json.loads(sdk_stream_data).get("data", {})
                for entry in sdk_data.values():
                    url = (entry.get("main") or {}).get("flv") or (
                        entry.get("main") or {}
                    ).get("hls")
                    if url:
                        candidates.append(url)
            except (TypeError, ValueError, AttributeError):
                pass

        flv_pull_url = stream_url.get("flv_pull_url") or {}
        if isinstance(flv_pull_url, dict):
            candidates.extend(flv_pull_url.values())
        for key in ("hls_pull_url", "rtmp_pull_url"):
            url = stream_url.get(key)
            if isinstance(url, str):
                candidates.append(url)

        for url in candidates:
            if not isinstance(url, str) or not url.startswith(("http://", "https://")):
                continue
            try:
                response = self.http_client.get(
                    url, stream=True, timeout=(5, 8), allow_redirects=True
                )
                try:
                    if response.status_code != StatusCode.OK:
                        continue
                    first_chunk = next(response.iter_content(chunk_size=1), b"")
                    if first_chunk:
                        return True
                finally:
                    response.close()
            except Exception:
                continue
        return False

    def get_sec_uid(self):
        """
        Returns the sec_uid of the authenticated user.
        """
        response = self._get_browser(f"{self.BASE_URL}/foryou", KIND_NAV)

        sec_uid = re.search('"secUid":"(.*?)",', response.text)
        if sec_uid:
            sec_uid = sec_uid.group(1)

        return sec_uid

    def get_user_from_room_id(self, room_id) -> str:
        """
        Given a room_id, I get the username
        """
        data = self._get_browser(
            f"{self.WEBCAST_URL}/webcast/room/info/?aid=1988&room_id={room_id}",
            KIND_XHR,
        ).json()

        if "Follow the creator to watch their LIVE" in json.dumps(data):
            raise UserLiveError(TikTokError.ACCOUNT_PRIVATE_FOLLOW)

        if "This account is private" in json.dumps(data):
            raise UserLiveError(TikTokError.ACCOUNT_PRIVATE)

        display_id = (data.get("data") or {}).get("owner", {}).get("display_id")
        if display_id is None:
            raise TikTokRecorderError(TikTokError.USERNAME_ERROR)

        return display_id

    def get_room_and_user_from_url(self, live_url: str, depth: int = 0):
        """Resolve a creator from any TikTok URL: profile, /live, or short link."""
        response = self._get_browser(
            live_url, KIND_NAV, allow_redirects=False
        )
        content = response.text or ""
        status = response.status_code

        if self._is_redirect(status):
            location = ""
            try:
                location = response.headers.get("Location", "") or ""
            except Exception:
                pass
            if not location or not isinstance(location, str):
                raise InvalidRedirectError(TikTokError.INVALID_TIKTOK_LIVE_URL)
            # Location may be relative ("/@user/live") — resolve it against the
            # URL that produced the redirect, not against the site root.
            target = urljoin(live_url, location)
            parsed = urlparse(target)
            if (
                parsed.scheme not in ("http", "https")
                or not parsed.netloc
                or depth >= 5
                or target.rstrip("/") == live_url.rstrip("/")
                or "tiktok.com" not in parsed.netloc.lower()
            ):
                # Loop, bad scheme or off-site Location: never label this as a
                # country block (it is a broken/short link, not a region gate).
                raise InvalidRedirectError(TikTokError.INVALID_TIKTOK_LIVE_URL)
            # vm.tiktok.com and region redirects land on the real profile.
            return self.get_room_and_user_from_url(target, depth + 1)

        user = None
        # /live URLs, profile URLs, and URLs with query strings all work.
        for source in (live_url, content):
            match = re.search(
                r"(?:https?://)?(?:www\.|vm\.|vt\.)?tiktok\.com/@([^/?#\s\"'<>]+)",
                source,
                re.IGNORECASE,
            )
            if match:
                user = match.group(1).strip("/")
                break

        if not user:
            raise LiveNotFound(TikTokError.INVALID_TIKTOK_LIVE_URL)

        return user, self.get_room_id_from_user(user)

    def _old_get_room_id_from_user(self, user: str) -> str:
        bump("room_lookup_legacy")
        params = {"uniqueId": user, "giftInfo": "false"}

        response = self._get_third_party(
            f"{self.EULER_API}/webcast/room_info",
            extra_headers={"x-api-key": ""},
            params=params,
        )

        if response.status_code != 200:
            raise UserLiveError(TikTokError.ROOM_ID_ERROR)

        data = response.json()

        room_id = data.get("data", {}).get("room_info", {}).get("id")
        if not room_id:
            raise UserLiveError(TikTokError.ROOM_ID_ERROR)

        return room_id

    def _get_room_id_from_tiktok_api(self, user: str) -> str | None:
        """Resolve a live room through TikTok's own user-room endpoints."""
        bump("room_lookup_tiktok")
        identity = self.browser_identity()
        web_params = {
            "aid": 1988,
            "app_language": identity["locale"],
            "app_name": "tiktok_web",
            "browser_language": identity["locale"],
            "browser_name": "Mozilla",
            "browser_online": "true",
            "browser_platform": identity["platform"],
            "browser_version": identity["ua"],
            "channel": "tiktok_web",
            "cookie_enabled": "true",
            "device_id": identity["device_id"],
            "device_platform": "web_pc",
            "focus_state": "true",
            "from_page": "user",
            "history_len": "4",
            "is_fullscreen": "false",
            "is_page_visible": "true",
            "os": identity["os"],
            "priority_region": identity["region"],
            "region": identity["region"],
            "user_is_login": "true" if self._has_cookies() else "false",
            "webcast_language": identity["language"],
            "uniqueId": user,
            "sourceType": 54,
        }
        endpoints = (
            (self.API_URL, web_params),
            (
                f"{self.WEBCAST_URL}/webcast/user/room/",
                web_params,
            ),
        )

        for endpoint, params in endpoints:
            try:
                response = self._get_browser(endpoint, KIND_XHR, params=params)
                if response.status_code != StatusCode.OK:
                    continue
                data = response.json()
            except Exception:
                # A rate-limited or malformed endpoint simply falls through to
                # the next resolver; the bounded retry lives in _get_browser.
                continue

            if not isinstance(data, dict):
                continue
            room = data.get("room") or data.get("data") or {}
            if not isinstance(room, dict):
                continue

            room_id = (
                room.get("room_id")
                or room.get("roomId")
                or (room.get("room_info") or {}).get("id")
                or (room.get("room_info") or {}).get("room_id")
                or (room.get("user") or {}).get("roomId")
                or (room.get("user") or {}).get("room_id")
            )
            if room_id:
                return str(room_id)

        return None

    def _get_room_id_from_live_page(self, user: str) -> str | None:
        """Extract a room ID embedded in the creator's public LIVE page."""
        bump("room_lookup_page")
        try:
            response = self._get_browser(
                f"{self.BASE_URL}/@{user}/live", KIND_NAV, retry=False
            )
        except Exception:
            return None

        if response.status_code != StatusCode.OK:
            return None

        content = response.text
        patterns = (
            r'"roomId"\s*:\s*"(\d+)"',
            r'"room_id"\s*:\s*"(\d+)"',
            r'"roomId"\s*:\s*(\d+)',
            r'"room_id"\s*:\s*(\d+)',
        )
        for pattern in patterns:
            match = re.search(pattern, content)
            if match:
                return match.group(1)
        return None

    def _tikrec_get_room_id_signed_url(self, user: str) -> str:
        bump("tikrec")
        try:
            response = self._get_third_party(
                f"{self.TIKREC_API}/tiktok/room/api/sign",
                params={"unique_id": user},
                timeout=(5, 10),
            )
            response.raise_for_status()
        except Exception as e:
            raise TikRecUnavailableError(
                f"tikrec signing service is unreachable: {e}"
            ) from e

        try:
            data = response.json()
        except ValueError as e:
            raise TikRecUnavailableError(
                "tikrec signing service returned an invalid response "
                "(expected JSON, got something else — the service may be down)."
            ) from e

        signed_path = data.get("signed_path")
        if not signed_path:
            raise TikRecUnavailableError(
                "tikrec signing service did not return a signed_path "
                "(the service may be down or overloaded)."
            )

        return f"{self.BASE_URL}{signed_path}"

    def _legacy_room_id(self, user: str) -> str | None:
        """Live-page scrape, then the unsigned legacy room API."""
        room_id = self._get_room_id_from_live_page(user)
        if room_id:
            return room_id
        return self._old_get_room_id_from_user(user)

    def get_room_id_from_user(self, user: str) -> str | None:
        """Given a username, get the room_id.

        The third-party tikrec signer is optional: when disabled (or down) we
        fall back entirely to TikTok's own endpoints and the live page.
        """
        room_id = self._get_room_id_from_tiktok_api(user)
        if room_id:
            return room_id

        if self.use_tikrec:
            try:
                signed_url = self._tikrec_get_room_id_signed_url(user)
            except TikRecUnavailableError as e:
                logger.warning(
                    f"[!] tikrec is unavailable ({e}). "
                    "Falling back to unsigned API — recording continues but may be less reliable."
                )
                return self._legacy_room_id(user)

            try:
                response = self._get_browser(signed_url, KIND_XHR)
                content = response.text
            except Exception as e:
                logger.warning(f"[!] Signed room lookup failed ({e}); using legacy API.")
                return self._legacy_room_id(user)

            if not content or "Please wait" in content:
                logger.warning(
                    "[!] TikTok/TikRec room lookup was challenged; "
                    "falling back to the legacy room API."
                )
                return self._legacy_room_id(user)

            try:
                data = response.json()
            except ValueError:
                return self._legacy_room_id(user)

            room_id = (data.get("data") or {}).get("user", {}).get("roomId")
            if room_id:
                return str(room_id)

        return self._legacy_room_id(user)

    def get_followers_list(self, sec_uid) -> list:
        """
        Returns all followers for the authenticated user by paginating
        """
        followers = []
        cursor = 0
        has_more = True

        ms_token_url = (
            f"{self.BASE_URL}/api/user/list/?"
            "WebIdLastTime=1747672102&aid=1988&app_language=it-IT&app_name=tiktok_web&"
            "browser_language=it-IT&browser_name=Mozilla&browser_online=true&"
            "browser_platform=Linux%20x86_64&"
            "browser_version=5.0%20%28X11%3B%20Linux%20x86_64%29%20AppleWebKit%2F537.36%20%28KHTML%2C%20like%20Gecko%29%20Chrome%2F140.0.0.0%20Safari%2F537.36&"
            "channel=tiktok_web&cookie_enabled=true&count=5&data_collection_enabled=true&"
            f"device_id={self.device_id}&device_platform=web_pc&focus_state=true&"
            "from_page=user&history_len=3&is_fullscreen=false&is_page_visible=true&"
            "maxCursor=0&minCursor=0&odinId=7246312836442604570&os=linux&priority_region=IT&"
            "referer=&region=IT&root_referer=https%3A%2F%2Fwww.tiktok.com%2Flive&scene=21&"
            "screen_height=1080&screen_width=1920&tz_name=Europe%2FRome&user_is_login=true&"
            "verifyFp=verify_mh4yf0uq_rdjp1Xwt_OoTk_4Jrf_AS8H_sp31opbnJFre&webcast_language=it-IT&"
            "msToken=GphHoLvRR4QxA5AWVwDkrs3AbumoK5H8toE8LVHtj6cce3ToGdXhMfvDWzOXG-0GXUWoaGVHrwGNA4k_NnjuFFnHgv2S5eMjsvtkAhwMPa13xLmvP7tumx0KreFjPwTNnOj-BvAkPdO5Zrev3hoFBD9lHVo=&X-Bogus=&X-Gnarly="
        )
        ms_token = self._get_browser(
            self._identity_query(ms_token_url), KIND_XHR
        ).cookies.get("msToken", "")

        while has_more:
            url = (
                "https://www.tiktok.com/api/user/list/?"
                "WebIdLastTime=1747672102&aid=1988&app_language=it-IT&app_name=tiktok_web"
                "&browser_language=it-IT&browser_name=Mozilla&browser_online=true"
                "&browser_platform=Linux%20x86_64&browser_version=5.0%20%28X11%3B%20Linux%20x86_64%29%20AppleWebKit%2F537.36%20%28KHTML%2C%20like%20Gecko%29%20Chrome%2F140.0.0.0%20Safari%2F537.36&channel=tiktok_web&"
                f"cookie_enabled=true&count=5&data_collection_enabled=true&device_id={self.device_id}"
                "&device_platform=web_pc&focus_state=true&from_page=user&history_len=3&"
                # Forward pagination advances maxCursor; minCursor stays 0.
                f"is_fullscreen=false&is_page_visible=true&maxCursor={cursor}&minCursor=0&"
                "odinId=7246312836442604570&os=linux&priority_region=IT&referer=&"
                "region=IT&scene=21&screen_height=1080&screen_width=1920"
                "&tz_name=Europe%2FRome&user_is_login=true&"
                f"secUid={sec_uid}&verifyFp=verify_mh4yf0uq_rdjp1Xwt_OoTk_4Jrf_AS8H_sp31opbnJFre&"
                f"webcast_language=it-IT&msToken={ms_token}&X-Bogus=&X-Gnarly="
            )

            url = self._identity_query(url)
            response = self._get_browser(url, KIND_XHR)

            if response.status_code != StatusCode.OK:
                raise TikTokRecorderError("Failed to retrieve followers list.")

            if not response.content:
                raise TikTokRecorderError("Empty response from TikTok followers API.")

            data = response.json()
            user_list = data.get("userList", [])

            for user in user_list:
                username = user.get("user", {}).get("uniqueId")
                if username:
                    followers.append(username)

            has_more = data.get("hasMore", False)
            new_cursor = data.get("maxCursor", 0)

            if not new_cursor or new_cursor == cursor:
                break

            cursor = new_cursor

        if not followers:
            raise TikTokRecorderError("Followers list is empty.")

        return followers

    def _get_stream_url_from_page(self, user: str) -> str | None:
        """
        Fallback: fetch the live page HTML and extract the stream URL directly.
        Used when the webcast API returns status code 4003110 (WAF/access restriction).
        """
        try:
            live_page_url = f"{self.BASE_URL}/@{user}/live"
            response = self._get_browser(live_page_url, KIND_NAV, retry=False)
            content = response.text

            flv_matches = re.findall(r'https?://[^\s"\'<>]+\.flv[^\s"\'<>]*', content)
            if flv_matches:
                # Prefer original (_or4) or SD quality
                for url in flv_matches:
                    url = html.unescape(url.rstrip("\\"))
                    if "_or4" in url or "_sd" in url:
                        logger.info(f"Found stream URL from page: {url[:80]}...")
                        return url
                return html.unescape(flv_matches[0].rstrip("\\"))

            hls_matches = re.findall(r'https?://[^\s"\'<>]+\.m3u8[^\s"\'<>]*', content)
            if hls_matches:
                return html.unescape(hls_matches[0].rstrip("\\"))

            return None
        except Exception as e:
            logger.warning(f"Failed to extract stream URL from page: {e}")
            return None

    def get_live_urls(self, room_id: str, user: str = None) -> list[str]:
        """Return candidate CDN URLs (flv or m3u8) from a single room/info call.

        If the API returns status code 4003110 and a username is provided,
        falls back to scraping the live page directly.
        """
        try:
            data = self._room_info_payload(room_id)
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {}

        if "This account is private" in json.dumps(data):
            raise UserLiveError(TikTokError.ACCOUNT_PRIVATE)

        status_code = data.get("status_code", 0)
        if status_code == 4003110:
            if user:
                logger.info(
                    "API blocked by WAF (4003110). Trying fallback: extract stream URL from live page..."
                )
                fallback_url = self._get_stream_url_from_page(user)
                if fallback_url:
                    return [fallback_url]
            raise UserLiveError(TikTokError.LIVE_RESTRICTION)

        room_data = data.get("data") or {}
        room_status = room_data.get("status")
        if room_status is not None and str(room_status) != "2":
            raise UserLiveError(TikTokError.USER_NOT_CURRENTLY_LIVE)

        streams = self.parse_room_streams(data)
        if not streams:
            logger.warning("No stream URLs found in room info.")
            return []
        return [s["url"] for s in streams]

    def get_live_url(self, room_id: str, user: str = None) -> str | None:
        """Return the first candidate CDN URL for the streaming."""
        live_urls = self.get_live_urls(room_id, user=user)
        if live_urls:
            return live_urls[0]
        return None

    def get_live_url_candidates(self, room_id: str, user: str = None) -> list[str]:
        """Return candidate CDN URLs for the streaming."""
        return self.get_live_urls(room_id, user=user)

    def download_live_stream(self, live_url: str):
        """Yield CDN chunks, recovering from a bounded number of TLS failures.

        Only failures that happen *before the first byte is emitted* are
        retried: a live CDN restarted mid-stream would duplicate bytes the
        recorder already wrote. Once streaming has started, a transport error
        propagates to the caller, whose outer loop rotates to the next CDN.
        Disk/write errors, cancellation and non-transport failures are never
        swallowed.
        """
        timeout = getattr(self, "stream_timeout", (10.0, 30.0))
        for attempt in range(_DOWNLOAD_TLS_RETRIES + 1):
            stream = None
            yielded = False
            try:
                stream = self._http_client_stream.get(
                    live_url, stream=True, timeout=timeout
                )
                stream.raise_for_status()
                for chunk in stream.iter_content(chunk_size=4096):
                    if chunk:
                        yielded = True
                        yield chunk
                return
            except BaseException as exc:
                if (
                    yielded
                    or attempt >= _DOWNLOAD_TLS_RETRIES
                    or isinstance(exc, (GeneratorExit, KeyboardInterrupt))
                    or not is_transient_transport_error(exc)
                ):
                    raise
                # A TLS record failure poisons pooled connections. Replace
                # them before retrying, then back off (never faster than the
                # current behaviour, which did not retry at all).
                self._refresh_http_sessions()
                delay = min(
                    _DOWNLOAD_RETRY_BASE_S * (2 ** attempt),
                    _DOWNLOAD_RETRY_MAX_S,
                )
                delay += random.uniform(0.0, _DOWNLOAD_RETRY_BASE_S)
                self._sleep(delay)
            finally:
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
