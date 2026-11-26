"""Stream resolution + same-origin proxying for browser playback.

Browsers cannot play TikTok FLV directly (no CORS + no FLV support), so we
resolve the CDN URLs server-side and proxy the bytes through localhost.
HLS playlists are rewritten so every segment also goes through the proxy.
"""
from __future__ import annotations

import re
from urllib.parse import quote, urljoin, urlparse

import requests

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.6478.127 Safari/537.36"
)

_HEADERS = {
    "User-Agent": _UA,
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.tiktok.com/",
    "Origin": "https://www.tiktok.com",
}

_ALLOWED_HOST_PARTS = ("tiktok", "ibytedtos", "byteoversea", "ttlivecdn", "tiktokcdn")


def _allowed(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
        return any(p in host for p in _ALLOWED_HOST_PARTS)
    except Exception:
        return False


def _session(cookies: dict | None = None, device_id: str | None = None, proxy: str | None = None) -> requests.Session:
    s = requests.Session()
    s.headers.update(_HEADERS)
    if proxy:
        s.proxies.update({"http": proxy, "https": proxy})
    if cookies:
        try:
            s.cookies.update(cookies)
        except Exception:
            pass
    if device_id:
        s.headers["X-Device-Id"] = str(device_id)
    return s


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
) -> None:
    """Stream bytes to `write(bytes)` until the upstream ends or stop is set.

    TikTok CDN reconnects resume with tag timestamps tens of minutes ahead of
    the bytes already sent. The recorder splices those jumps onto one
    continuous timeline (``FlvTimestampNormalizer``), but the live preview used
    to forward the raw bytes, so the browser player froze until its clock
    caught up. Normalize here too, using exactly the same rules.
    """
    from gui.recorder_service import FlvTimestampNormalizer

    s = _session(cookies, device_id, proxy)
    normalizer = FlvTimestampNormalizer(on_splice=on_splice) if normalize else None
    try:
        with s.get(url, stream=True, timeout=(10, 30)) as r:
            r.raise_for_status()
            for chunk in r.iter_content(chunk_size=64 * 1024):
                if should_stop and should_stop():
                    return
                if chunk:
                    if normalizer is None:
                        write(chunk)
                    else:
                        fixed = normalizer.feed(chunk)
                        if fixed:
                            write(fixed)
    except Exception:
        return
    finally:
        try:
            s.close()
        except Exception:
            pass


# ---------------------------------------------------------------- HLS proxy
def fetch_playlist(url: str, name: str, q: int, cookies=None, device_id=None, proxy=None) -> str:
    s = _session(cookies, device_id, proxy)
    try:
        r = s.get(url, timeout=15)
        r.raise_for_status()
        text = r.text
    finally:
        try:
            s.close()
        except Exception:
            pass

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
        with s.get(url, stream=True, timeout=(10, 30)) as r:
            r.raise_for_status()
            for chunk in r.iter_content(chunk_size=64 * 1024):
                if should_stop and should_stop():
                    return
                if chunk:
                    write(chunk)
    except Exception:
        return
    finally:
        try:
            s.close()
        except Exception:
            pass
