"""One coherent browser identity for every outbound request.

All header sets are derived from a single Chrome version so the User-Agent,
the Sec-Ch-Ua brands and the curl_cffi impersonation target can never drift
apart. ``headers_for`` returns only the per-request overrides that differ from
curl_cffi's impersonation template; ``full_headers`` materialises a complete
set for plain ``requests`` sessions (Termux fallback, media proxying).
"""
from __future__ import annotations

import secrets
from urllib.parse import urlparse

KIND_NAV = "web_navigation"
KIND_XHR = "web_xhr"
KIND_MEDIA = "web_media"
KIND_API = "third_party_api"

# Known stable builds; an unknown major falls back to a coherent x.0.0.0 build.
_CHROME_BUILDS = {
    "136": "136.0.7103.92",
    "135": "135.0.7049.115",
    "126": "126.0.6478.127",
}

_NAV_ACCEPT = (
    "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,"
    "image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7"
)
_JSON_ACCEPT = "application/json, text/plain, */*"

# Two-label suffixes need a third label to form the registrable domain.
_TWO_LABEL_SUFFIXES = {"co.uk", "com.au", "co.jp", "com.br", "co.nz", "co.in"}


def _new_device_id() -> str:
    """A stable-looking web device id, in the same range TikTok issues."""
    return str(secrets.randbelow(9_000_000_000_000_000_000) + 1_000_000_000_000_000_000)


def _version_parts(version: str) -> tuple[str, str]:
    raw = str(version or "136").strip()
    lowered = raw.lower()
    # Accept the same "chrome136" spelling used by settings and callers as
    # well as the "chrome/136" form, otherwise the major becomes "chrome136"
    # and both the UA build and the derived impersonation target are mangled.
    if lowered.startswith("chrome/"):
        raw = raw[7:]
    elif lowered.startswith("chrome"):
        raw = raw[6:]
    # "chrome 136" (and "chrome/ 136") leave leading whitespace behind after
    # the prefix is removed; without another strip the major becomes " 136"
    # and both the UA build and the impersonation target are mangled.
    raw = raw.strip()
    parts = raw.split(".")
    major = parts[0] or "136"
    build = raw if len(parts) > 1 else _CHROME_BUILDS.get(major, f"{major}.0.0.0")
    return major, build


def _host(url: str | None) -> str:
    if not url:
        return ""
    text = str(url).strip()
    if "://" not in text:
        text = "https://" + text
    try:
        return (urlparse(text).hostname or "").lower().rstrip(".")
    except Exception:
        return ""


def _origin(url: str | None) -> str:
    if not url:
        return ""
    text = str(url)
    if "://" not in text:
        text = "https://" + text
    try:
        parsed = urlparse(text)
    except Exception:
        return ""
    if not parsed.scheme:
        return ""
    try:
        # .port raises ValueError for malformed ports (e.g. "https://h:bad/").
        # A garbage port must not break request-header construction.
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return ""
    if not hostname:
        return ""
    host = hostname.lower().rstrip(".")
    if port and not ((parsed.scheme == "https" and port == 443) or (parsed.scheme == "http" and port == 80)):
        host = f"{host}:{port}"
    return f"{parsed.scheme.lower()}://{host}"


def _registrable(host: str) -> str:
    parts = [p for p in host.split(".") if p]
    if len(parts) <= 2:
        return host
    if ".".join(parts[-2:]) in _TWO_LABEL_SUFFIXES and len(parts) >= 3:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _site_relation(url: str | None, referer: str | None) -> str:
    """Return the Sec-Fetch-Site value implied by a URL and its referrer."""
    if not referer:
        return "none"
    if _origin(url) == _origin(referer):
        return "same-origin"
    target, source = _host(url), _host(referer)
    if target and source and _registrable(target) == _registrable(source):
        return "same-site"
    return "cross-site"


def _default_referer(url: str | None) -> str:
    """A real in-site referrer for XHRs when the caller did not supply one."""
    origin = _origin(url)
    if is_tiktok_host(url):
        # Browser XHRs to webcast.tiktok.com come from the main TikTok site.
        return "https://www.tiktok.com/"
    return f"{origin}/" if origin else ""


def is_tiktok_host(url: str) -> bool:
    """True only for TikTok's own site (never third parties or CDN assets)."""
    host = _host(url)
    return host == "tiktok.com" or host.endswith(".tiktok.com")


class BrowserProfile:
    """A single, self-consistent Chrome identity and its header factories."""

    def __init__(
        self,
        version: str = "136",
        locale: str = "en-US",
        impersonate: str | None = None,
        http2_enabled: bool = True,
        tls_version: str = "auto",
        device_id: str | None = None,
    ) -> None:
        self.version, self.build = _version_parts(version)
        self.locale = str(locale or "en-US").replace("_", "-")
        # Derive the impersonation target from the same version as the UA and
        # the client hints unless the caller explicitly pins a different one,
        # so BrowserProfile("135") cannot advertise Chrome 135 with a Chrome
        # 136 TLS/TLS-header template.
        self.impersonate = str(impersonate or f"chrome{self.version}")
        self.http2_enabled = bool(http2_enabled)
        self.tls_version = str(tls_version or "auto").lower()
        self.device_id = str(device_id) if device_id else _new_device_id()

    # ------------------------------------------------------------------
    # Identity
    # ------------------------------------------------------------------
    def user_agent(self) -> str:
        return (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            f"(KHTML, like Gecko) Chrome/{self.build} Safari/537.36"
        )

    def impersonate_target(self) -> str:
        return self.impersonate

    def _language(self) -> str:
        loc = self.locale or "en-US"
        base = loc.split("-")[0]
        return loc if base == loc else f"{loc},{base};q=0.9"

    def _brands(self) -> str:
        v = self.version
        # Chrome's current GREASE brand is spelled with a dot/slash; the old
        # "Not/A)Brand" spelling is deliberately never emitted.
        return f'"Chromium";v="{v}", "Google Chrome";v="{v}", "Not.A/Brand";v="99"'

    def _full_versions(self) -> str:
        b = self.build
        return (
            f'"Chromium";v="{b}", "Google Chrome";v="{b}", '
            '"Not.A/Brand";v="99.0.0.0"'
        )

    def _base(self, with_hints: bool) -> dict:
        headers = {
            "User-Agent": self.user_agent(),
            "Accept-Language": self._language(),
        }
        if with_hints:
            headers.update(
                {
                    "Sec-Ch-Ua": self._brands(),
                    "Sec-Ch-Ua-Mobile": "?0",
                    "Sec-Ch-Ua-Platform": '"Windows"',
                    "Sec-Ch-Ua-Full-Version-List": self._full_versions(),
                }
            )
        return headers

    # ------------------------------------------------------------------
    # Per-request overrides
    # ------------------------------------------------------------------
    def headers_for(self, kind: str, url: str | None = None, referer: str | None = None) -> dict:
        """Minimal overrides for curl_cffi's impersonation template.

        The browser's template (header names, casing and order) is left intact;
        only the fields that must change for this request kind are returned.
        No cookies or device ids are ever placed here: those belong to scoped
        session cookie jars and, for TikTok only, an explicit per-request hint.
        """
        if kind == KIND_API:
            # Neutral third-party call: no browser hints, cookies or device id.
            return {
                "User-Agent": self.user_agent(),
                "Accept": _JSON_ACCEPT,
                "Accept-Language": self._language(),
            }

        if kind == KIND_MEDIA:
            # CDN media: browser identity only, no fetch metadata / origin / id.
            return {
                "User-Agent": self.user_agent(),
                "Accept": "*/*",
                "Accept-Language": self._language(),
            }

        if kind == KIND_XHR:
            headers = self._base(with_hints=True)
            headers["Accept"] = _JSON_ACCEPT
            headers["Sec-Fetch-Mode"] = "cors"
            headers["Sec-Fetch-Dest"] = "empty"
            # A real XHR always has a referrer; derive one when not supplied.
            ref = referer or _default_referer(url)
            site = _site_relation(url, ref)
            if site in ("none", "cross-site"):
                ref = _default_referer(url)
                site = _site_relation(url, ref)
            headers["Sec-Fetch-Site"] = "same-origin" if site == "same-origin" else "same-site"
            if ref:
                headers["Referer"] = ref
            origin = _origin(ref)
            if origin:
                headers["Origin"] = origin
            # No Upgrade-Insecure-Requests / Sec-Fetch-User here: the caller's
            # session suppresses those navigation-only template fields.
            return headers

        # Web navigation: no Origin; navigation-only fields only make sense
        # together with a same-site referrer (never "none" plus a Referer).
        headers = self._base(with_hints=True)
        headers["Accept"] = _NAV_ACCEPT
        headers["Priority"] = "u=0, i"
        headers["Sec-Fetch-Mode"] = "navigate"
        headers["Sec-Fetch-Dest"] = "document"
        site = _site_relation(url, referer)
        headers["Sec-Fetch-Site"] = site
        if site in ("same-origin", "same-site") and referer:
            headers["Referer"] = referer
            headers["Upgrade-Insecure-Requests"] = "1"
            headers["Sec-Fetch-User"] = "?1"
        return headers

    # ------------------------------------------------------------------
    # Complete set for plain requests sessions
    # ------------------------------------------------------------------
    def full_headers(self, kind: str, url=None, referer=None) -> dict:
        """A complete, coherent header set for plain ``requests`` sessions."""
        headers = {
            key: value
            for key, value in self.headers_for(kind, url=url, referer=referer).items()
            if value is not None
        }
        # Identity is always present, even for neutral/third-party calls.
        headers.setdefault("User-Agent", self.user_agent())
        headers.setdefault("Accept-Language", self._language())

        if kind == KIND_NAV:
            headers.setdefault("Sec-Fetch-Site", "none")
            if headers["Sec-Fetch-Site"] == "none":
                headers.pop("Referer", None)
            headers.setdefault("Accept", _NAV_ACCEPT)
        elif kind == KIND_XHR:
            headers.pop("Upgrade-Insecure-Requests", None)
            headers.pop("Sec-Fetch-User", None)
            headers.setdefault("Accept", _JSON_ACCEPT)
        elif kind == KIND_MEDIA:
            headers.setdefault("Accept", "*/*")
        elif kind == KIND_API:
            headers.setdefault("Accept", _JSON_ACCEPT)

        # These must never appear on third-party or CDN asset requests.
        if kind in (KIND_MEDIA, KIND_API):
            for prefix in ("sec-fetch-", "sec-ch-ua", "origin", "x-device-id", "cookie"):
                for key in list(headers):
                    if key.lower().startswith(prefix):
                        headers.pop(key)
        return headers
