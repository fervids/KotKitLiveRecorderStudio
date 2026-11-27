"""Stream resolution + same-origin proxying for browser playback.

Browsers cannot play TikTok FLV directly (no CORS + no FLV support), so we
resolve the CDN URLs server-side and proxy the bytes through localhost.
HLS playlists are rewritten so every segment also goes through the proxy.
Media requests deliberately use one long-lived plain ``requests`` session:
no impersonation, no pacing and no browser fetch metadata for CDN assets.
"""
from __future__ import annotations

import re
import threading
import time
from collections import OrderedDict
from urllib.parse import quote, urljoin, urlparse

import requests

try:
    from http_utils.fingerprint import BrowserProfile, KIND_MEDIA, is_tiktok_host
except ImportError:  # pragma: no cover - standalone launch without src on path
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from http_utils.fingerprint import BrowserProfile, KIND_MEDIA, is_tiktok_host

try:
    from utils.logger_manager import logger
except ImportError:  # pragma: no cover - standalone launch without src on path
    import logging

    logger = logging.getLogger(__name__)

_MEDIA_PROFILE = BrowserProfile()

# Kept for callers that imported these constants before the shared profile.
_UA = _MEDIA_PROFILE.user_agent()
_HEADERS = _MEDIA_PROFILE.full_headers(KIND_MEDIA)

_ALLOWED_HOST_PARTS = ("tiktok", "ibytedtos", "byteoversea", "ttlivecdn", "tiktokcdn")

_FLV_TIMEOUT = (10, 30)
_PLAYLIST_TIMEOUT = 15
_COOKIE_DOMAIN = ".tiktok.com"

# A requests.Session is not thread-safe, so each thread gets its own session
# for a given (proxy, device, cookies) configuration. The cache is a bounded
# LRU: editing cookies or switching threads must not leak sockets forever.
_MAX_MEDIA_SESSIONS = 16
_MEDIA_SESSIONS: "OrderedDict[tuple, requests.Session]" = OrderedDict()
_MEDIA_SESSION_LOCK = threading.Lock()


def _allowed(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
        return any(p in host for p in _ALLOWED_HOST_PARTS)
    except Exception:
        return False


def _cookie_items(cookies) -> tuple:
    """Stable cookie fingerprint, usable as part of a session cache key."""
    if not cookies:
        return ()
    if hasattr(cookies, "items"):
        try:
            return tuple(sorted((str(k), str(v)) for k, v in cookies.items()))
        except Exception:
            pass
    try:
        return tuple(sorted((str(c.name), str(c.value)) for c in cookies))
    except Exception:
        return ()


def _close_session(session: requests.Session):
    try:
        session.close()
    except Exception:
        pass


def close_sessions():
    """Close every cached media session (call on application shutdown)."""
    with _MEDIA_SESSION_LOCK:
        sessions = list(_MEDIA_SESSIONS.values())
        _MEDIA_SESSIONS.clear()
    for session in sessions:
        _close_session(session)


def _session(cookies: dict | None = None, device_id: str | None = None, proxy: str | None = None) -> requests.Session:
    # The thread id is part of the key: never hand one Session to two threads.
    key = (
        threading.get_ident(), proxy or "", str(device_id or ""), _cookie_items(cookies)
    )
    with _MEDIA_SESSION_LOCK:
        session = _MEDIA_SESSIONS.get(key)
        if session is None:
            session = requests.Session()
            session.headers.update(_HEADERS)
            if proxy:
                session.proxies.update({"http": proxy, "https": proxy})
            _MEDIA_SESSIONS[key] = session
        else:
            _MEDIA_SESSIONS.move_to_end(key)

        # Cookies live in the jar with an explicit TikTok domain. requests
        # enforces that scope, so CDN assets never receive them.
        for name, value in key[3]:
            try:
                session.cookies.set(name, value, domain=_COOKIE_DOMAIN, path="/")
            except (AttributeError, TypeError):
                # A jar that cannot store a domain-scoped cookie would turn
                # this into a domain-less cookie sent to every CDN/third-party
                # host. Dropping it is the only safe option.
                logger.debug(
                    "Skipping cookie %r: media session jar cannot store a "
                    "domain-scoped cookie",
                    name,
                )

        while len(_MEDIA_SESSIONS) > _MAX_MEDIA_SESSIONS:
            _, evicted = _MEDIA_SESSIONS.popitem(last=False)
            _close_session(evicted)
    return session


def _request_headers(url: str, device_id: str | None = None) -> dict:
    """Media identity from the shared profile; device id only for TikTok."""
    headers = _MEDIA_PROFILE.headers_for(KIND_MEDIA, url=url)
    if device_id and is_tiktok_host(url):
        headers["X-Device-Id"] = str(device_id)
    return headers


def _api(cookies=None, proxy=None, device_id=None, use_tikrec: bool = True):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from core.tiktok_api import TikTokAPI
    return TikTokAPI(
        proxy=proxy or None,
        cookies=cookies or None,
        device_id=device_id,
        use_tikrec=use_tikrec,
    )


def fetch_streams(
    room_id: str,
    user: str | None = None,
    cookies=None,
    proxy=None,
    device_id=None,
    payload: dict | None = None,
) -> list[dict]:
    """Return [{label, url, format, level}] best-first.

    Pass an already-fetched room/info `payload` to avoid a second request.
    Parsing lives in the core API so checks, previews and recording all use
    the same logic.
    """
    from core.tiktok_api import TikTokAPI

    if payload is None:
        try:
            api = _api(cookies=cookies, proxy=proxy, device_id=device_id)
            response = api.http_client.get(
                f"{api.WEBCAST_URL}/webcast/room/info/?aid=1988&room_id={room_id}"
            )
            try:
                payload = response.json()
            finally:
                close = getattr(response, "close", None)
                if close:
                    close()
        except Exception:
            payload = {}

    out: list[dict] = TikTokAPI.parse_room_streams(payload or {})

    if not out:
        # Last resort: the recorder's own candidate list.
        try:
            api = _api(cookies=cookies, proxy=proxy, device_id=device_id)
            for i, url in enumerate(api.get_live_url_candidates(room_id, user=user)):
                out.append(
                    {
                        "label": f"Stream {i + 1}",
                        "url": url,
                        "format": "hls" if ".m3u8" in url else "flv",
                        "level": -i,
                    }
                )
        except Exception:
            pass
    return out


# ---------------------------------------------------------------- FLV proxy
def pipe_flv(
    url: str,
    write,
    cookies=None,
    device_id=None,
    should_stop=None,
    proxy=None,
    normalize: bool = True,
    on_splice=None,
    reconnect: bool = False,
    max_failures: int = 3,
    retry_delay: float = 0.8,
) -> None:
    """Stream bytes to `write(bytes)` until stopped.

    TikTok CDN reconnects resume with tag timestamps tens of minutes ahead of
    the bytes already sent. The recorder splices those jumps onto one
    continuous timeline (``FlvTimestampNormalizer``), so the preview does the
    same here.

    A CDN connection also ends on its own every few minutes. Closing the HTTP
    response at that point looks like a clean EOF to mpegts.js: the picture
    freezes and the player never recovers. When ``reconnect`` is set we reopen
    the upstream transparently on the *same* HTTP response, keeping one
    normalizer (hence one continuous timestamp timeline) across all attempts.
    Consecutive empty attempts are capped so an offline account cannot keep a
    retry loop alive forever. A client write error always propagates so the
    handler can tear the connection down.
    """
    from gui.recorder_service import FlvTimestampNormalizer

    client_gone = False

    def emit(data: bytes):
        # Socket failures mean the browser hung up; never treat them as an
        # upstream retry, or a dead preview would loop forever.
        nonlocal client_gone
        try:
            write(data)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            client_gone = True
            raise

    s = _session(cookies, device_id, proxy)
    normalizer = FlvTimestampNormalizer(on_splice=on_splice) if normalize else None
    failures = 0
    while True:
        if should_stop and should_stop():
            return
        got_bytes = False
        tags_before = normalizer.tag_count if normalizer else 0
        response = None
        try:
            response = s.get(
                url,
                stream=True,
                timeout=_FLV_TIMEOUT,
                headers=_request_headers(url, device_id),
            )
            response.raise_for_status()
            chunks = response.iter_content(chunk_size=64 * 1024)
            while True:
                if should_stop and should_stop():
                    return
                try:
                    chunk = next(chunks)
                except StopIteration:
                    break
                except Exception:  # upstream dropped mid-stream: reconnect
                    break
                if not chunk:
                    continue
                got_bytes = True
                fixed = normalizer.feed(chunk) if normalizer else chunk
                if fixed:
                    emit(fixed)
            if normalizer is not None:
                tail = normalizer.finish()
                if tail:
                    emit(tail)
        except Exception:
            if client_gone:
                raise
            # upstream/connect failure: handled by the retry logic below
        finally:
            if response is not None:
                try:
                    close = getattr(response, "close", None)
                    if close:
                        close()
                except Exception:
                    pass

        if not reconnect or (should_stop and should_stop()):
            return
        # Bytes without a new tag (e.g. an FLV header from a stream that has
        # already ended) are not progress: don't spin forever on them.
        progressed = (normalizer.tag_count > tags_before) if normalizer else got_bytes
        if progressed:
            failures = 0
            delay = retry_delay
        else:
            failures += 1
            if failures >= max(1, max_failures):
                return
            delay = min(retry_delay * (2 ** (failures - 1)), 3.0)
        # Wait in small slices so a client disconnect stops the retry promptly.
        waited = 0.0
        while waited < delay:
            if should_stop and should_stop():
                return
            time.sleep(0.1)
            waited += 0.1


# ---------------------------------------------------------------- HLS proxy
def fetch_playlist(url: str, name: str, q: int, cookies=None, device_id=None, proxy=None) -> str:
    s = _session(cookies, device_id, proxy)
    r = s.get(
        url,
        timeout=_PLAYLIST_TIMEOUT,
        headers=_request_headers(url, device_id),
    )
    r.raise_for_status()
    text = r.text

    def proxied(target: str) -> str:
        absolute = urljoin(url, target)
        return f"/hls/{quote(name)}/asset?q={q}&u={quote(absolute, safe='')}"

    lines = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            lines.append(line)
            continue
        if stripped.startswith("#"):
            lines.append(
                re.sub(
                    r'URI="([^"]+)"',
                    lambda m: f'URI="{proxied(m.group(1))}"',
                    line,
                )
            )
        else:
            lines.append(proxied(stripped))
    return "\n".join(lines) + "\n"


def pipe_asset(url: str, write, cookies=None, device_id=None, should_stop=None, proxy=None) -> None:
    if not _allowed(url):
        return
    s = _session(cookies, device_id, proxy)
    try:
        with s.get(
            url,
            stream=True,
            timeout=_FLV_TIMEOUT,
            headers=_request_headers(url, device_id),
        ) as r:
            r.raise_for_status()
            for chunk in r.iter_content(chunk_size=64 * 1024):
                if should_stop and should_stop():
                    return
                if chunk:
                    write(chunk)
    except Exception:
        return
