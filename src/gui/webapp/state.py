"""Application state: accounts, jobs, settings, stats, events."""
from __future__ import annotations

import json
import hashlib
import queue
import re
import shutil
import subprocess
import uuid
from concurrent.futures import ThreadPoolExecutor
import threading
import time
import random
from collections import deque
from dataclasses import asdict
from pathlib import Path
from urllib.parse import quote

from gui.live_info import LiveInfoFetcher
from gui.recorder_service import RecordingJob
from utils.notifier import notify_async
from utils.encoder import resolve_encoder, encoder_args
from utils.request_metrics import bump
from gui.webapp.storage import StateStorage

# Politeness helpers are optional during staged rollout: keep the app working
# (and old settings files loadable) even if a helper module is not present.
try:
    from http_utils.pacing import PacingPolicy, RequestPacer
except ImportError:
    PacingPolicy = None
    RequestPacer = None

try:
    from http_utils.fingerprint import BrowserProfile
except ImportError:
    BrowserProfile = None


class _PacedLiveInfoFetcher(LiveInfoFetcher):
    """Live-info fetcher whose API client shares the app's identity and pacer."""

    def __init__(self, *args, profile=None, pacing=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._shared_profile = profile
        self._shared_pacing = pacing

    def _api(self):
        from core.tiktok_api import TikTokAPI

        kwargs = dict(
            proxy=self.proxy or None,
            cookies=self.cookies or None,
            device_id=self.device_id,
            use_tikrec=self.use_tikrec,
        )
        extras = {}
        if self._shared_profile is not None:
            extras["profile"] = self._shared_profile
        if self._shared_pacing is not None:
            extras["pacing"] = self._shared_pacing
        try:
            return TikTokAPI(**kwargs, **extras)
        except TypeError:
            return TikTokAPI(**kwargs)


ROOT = Path(__file__).resolve().parents[3]
# Embedded SQLite database is the live state store, created and managed by the
# app itself. The old JSON file is kept only as a one-time migration source and
# as a human-readable backup format; it is never written again.
STATE_DB_PATH = ROOT / "gui_state.sqlite3"
STATE_PATH = ROOT / "gui_state.json"
COOKIES_PATH = ROOT / "src" / "cookies.json"

DEFAULT_SETTINGS = {
    "output_dir": str(Path.home() / "Videos" / "TikTokRecorder"),
    "poll_interval": 90,
    "auto_record": False,
    "notify_all_live": False,
    "max_concurrent": 9,
    "bitrate": "",
    "ffmpeg_path": "ffmpeg",
    "telegram": False,
    "preview_quality": "best",
    "strip_limit": 9,
    "min_free_gb": 5,
    "retention_days": 0,
    "max_recording_seconds": 0,
    "theme": "dark",
    "use_tikrec": True,
    "check_concurrency": 3,
    "proxy": "",
    "webhook_url": "",
    "notify_on_live": True,
    "notify_on_start": False,
    "notify_on_finish": True,
    "notify_on_error": True,
    "notify_sound": True,
    "encoder": "auto",
    "rate_saver": True,
    "offline_backoff_max": 900,
    # Humanised pacing / browser identity. Conservative defaults only slow
    # requests down; they never bypass a server-side limit or challenge.
    "fingerprint_profile": "chrome136",
    "locale": "en-US",
    "http2_enabled": True,
    "tls_version": "auto",
    "request_timeout_s": 15,
    "min_request_gap_ms": 500,
    "gap_jitter_ms": 700,
    "jitter_profile": "lognormal",
    "jitter_cv": 0.35,
    "jitter_min_s": 3,
    "jitter_max_s": 25,
    "phase_spread": True,
    "scheduler_tick_s": 10,
    "respect_retry_after": True,
    "adaptive_enabled": True,
    "max_detect_delay_s": 120,
    "human_window_enabled": False,
}


def unlink_recording_sidecars(path: Path) -> None:
    """Remove the metadata and thumbnail files belonging to a deleted video."""
    for suffix in (".json", ".jpg"):
        try:
            path.with_suffix(suffix).unlink(missing_ok=True)
        except OSError:
            pass


# Only these keys take part in the cached pacer/profile identity, so ordinary
# settings (output dir, theme, …) never rebuild a shared pacing object.
_PACING_KEYS = (
    "min_request_gap_ms", "gap_jitter_ms", "jitter_profile", "jitter_cv",
    "jitter_min_s", "jitter_max_s", "respect_retry_after", "adaptive_enabled",
    "max_detect_delay_s", "human_window_enabled", "phase_spread",
    "scheduler_tick_s",
)
_FINGERPRINT_KEYS = ("fingerprint_profile", "locale", "http2_enabled", "tls_version")

# A quick-add resolves the live status inline, so it must never hang the HTTP
# worker forever. Network calls already carry timeouts; these are the defensive
# wall-clock bounds around the synchronous check and any in-flight poll.
_QUICK_ADD_CHECK_TIMEOUT_S = 60.0
_QUICK_ADD_CHECK_WAIT_S = 30.0
_QUICK_ADD_ERROR = "Could not resolve live status right now. Please try again."

_PACER_CACHE: dict = {}
_PROFILE_CACHE: dict = {}
_PACING_LOCK = threading.Lock()


def _number(value, default):
    """Coerce a setting to float, tolerating None/blank/garbage values."""
    try:
        if value is None or value == "":
            return float(default)
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _integer(value, default):
    try:
        if value is None or value == "":
            return int(default)
        return int(value)
    except (TypeError, ValueError):
        return int(default)


def _settings_signature(settings: dict, keys) -> tuple:
    return tuple((key, str(settings.get(key))) for key in keys)


def _build_pacer(settings: dict):
    if RequestPacer is None:
        return None
    kwargs = dict(
        enabled=True,
        min_gap_ms=max(0, _integer(settings.get("min_request_gap_ms"), 500)),
        gap_jitter_ms=max(0, _integer(settings.get("gap_jitter_ms"), 700)),
        jitter_profile=str(settings.get("jitter_profile") or "lognormal"),
        jitter_cv=max(0.0, _number(settings.get("jitter_cv"), 0.35)),
        jitter_min_s=max(0.0, _number(settings.get("jitter_min_s"), 3.0)),
        jitter_max_s=max(0.0, _number(settings.get("jitter_max_s"), 25.0)),
        respect_retry_after=bool(settings.get("respect_retry_after", True)),
        adaptive_enabled=bool(settings.get("adaptive_enabled", True)),
        max_detect_delay_s=max(65.0, _number(settings.get("max_detect_delay_s"), 120.0)),
        human_window_enabled=bool(settings.get("human_window_enabled", False)),
    )
    try:
        return RequestPacer(PacingPolicy(**kwargs))
    except TypeError:
        # An older/newer helper signature must not break the app.
        try:
            return RequestPacer()
        except Exception:
            return None
    except Exception:
        return None


def _build_profile(settings: dict):
    if BrowserProfile is None:
        return None
    name = str(settings.get("fingerprint_profile") or "chrome136")
    version = name[6:] if name.lower().startswith("chrome") else name
    version = version or "136"
    kwargs = dict(
        version=version,
        locale=str(settings.get("locale") or "en-US"),
        impersonate=f"chrome{version}",
        http2_enabled=bool(settings.get("http2_enabled", True)),
        tls_version=str(settings.get("tls_version") or "auto"),
        device_id=None,
    )
    try:
        return BrowserProfile(**kwargs)
    except TypeError:
        try:
            return BrowserProfile()
        except Exception:
            return None
    except Exception:
        return None


def _cached(cache: dict, key: tuple, factory):
    with _PACING_LOCK:
        value = cache.get(key)
        if value is None:
            value = factory()
            cache[key] = value
            if len(cache) > 8:
                cache.clear()
                cache[key] = value
        return value


_COOKIE_CACHE: tuple | None = None
_COOKIE_CACHE_DATA: list = []
# Signature and data must always be swapped together, or one thread can pair
# a fresh signature with data read before the last cookie edit.
_COOKIE_CACHE_LOCK = threading.Lock()


def invalidate_cookie_cache():
    global _COOKIE_CACHE, _COOKIE_CACHE_DATA
    with _COOKIE_CACHE_LOCK:
        _COOKIE_CACHE = None
        _COOKIE_CACHE_DATA = []


def _read_cookie_sources() -> list[tuple[Path, dict]]:
    """Read cookie files, caching by mtime/size so checks don't hit the disk."""
    global _COOKIE_CACHE, _COOKIE_CACHE_DATA
    with _COOKIE_CACHE_LOCK:
        files = [COOKIES_PATH]
        files.extend(
            p for p in sorted(COOKIES_PATH.parent.glob("cookies-*.json")) if p.is_file()
        )
        signature = []
        for path in files:
            try:
                st = path.stat()
                signature.append((str(path), st.st_mtime_ns, st.st_size))
            except OSError:
                signature.append((str(path), None, None))
        current = tuple(signature)
        if current == _COOKIE_CACHE:
            return _COOKIE_CACHE_DATA
        sources: list[tuple[Path, dict]] = []
        for path in files:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                data = {}
            sources.append((path, data))
        _COOKIE_CACHE = current
        _COOKIE_CACHE_DATA = sources
        return sources


def read_cookie_profiles() -> list[dict]:
    profiles = []
    sources = _read_cookie_sources()
    for index, (source_path, value) in enumerate(sources):
        if isinstance(value, dict) and isinstance(value.get("cookies"), dict):
            entries = [value]
        elif isinstance(value, list):
            entries = value
        else:
            entries = [{"name": f"cookie-{index + 1}", "cookies": value}]
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            cookies = entry.get("cookies", entry)
            if not isinstance(cookies, dict) or not cookies:
                continue
            fingerprint = cookies.get("sessionid") or json.dumps(cookies, sort_keys=True)
            device_id = str(
                int(hashlib.sha256(str(fingerprint).encode()).hexdigest()[:16], 16)
            )
            profiles.append(
                {
                    "name": str(entry.get("name") or f"cookie-{len(profiles) + 1}"),
                    "cookies": cookies,
                    "device_id": str(entry.get("device_id") or device_id),
                    "index": len(profiles),
                    "source": str(source_path),
                }
            )
    return profiles


def read_cookies() -> dict:
    profiles = read_cookie_profiles()
    return profiles[0]["cookies"] if profiles else {}


def _cookie_profile(index: int | None) -> dict:
    profiles = read_cookie_profiles()
    if not profiles:
        return {"cookies": {}, "device_id": None, "name": "guest"}
    return profiles[(index or 0) % len(profiles)]


def cookie_profiles_public() -> list[dict]:
    """Profile summaries without exposing cookie values."""
    app = globals().get("STATE")
    accounts = app.accounts if app is not None else {}
    out = []
    for profile in read_cookie_profiles():
        index = profile["index"]
        out.append(
            {
                "index": index,
                "name": profile["name"],
                "device_id": profile["device_id"],
                "source": Path(profile["source"]).name,
                "keys": sorted(profile["cookies"].keys()),
                "has_session": bool(
                    profile["cookies"].get("sessionid")
                    or profile["cookies"].get("sessionid_ss")
                ),
                "accounts": [
                    a["username"]
                    for a in accounts.values()
                    if a.get("cookie_profile") == index
                ],
            }
        )
    return out


_COOKIE_PROFILE_LOCK = threading.Lock()


def _cookie_profile_path(name: str) -> Path:
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", (name or "account").strip()).strip("-")[
        :48
    ] or "account"
    # A random suffix is unique even for several adds in the same second.
    return COOKIES_PATH.parent / f"cookies-{slug}-{uuid.uuid4().hex[:16]}.json"


def add_cookie_profile(name: str, cookies: dict) -> list[dict] | None:
    if not isinstance(cookies, dict) or not cookies:
        return None
    with _COOKIE_PROFILE_LOCK:
        path = _cookie_profile_path(name)
        path.write_text(
            json.dumps(
                {"name": str(name or path.stem)[:80], "cookies": cookies}, indent=2
            ),
            encoding="utf-8",
        )
        invalidate_cookie_cache()
        return cookie_profiles_public()


def update_cookie_profile(index: int, data: dict) -> list[dict] | None:
    profiles = read_cookie_profiles()
    if not 0 <= index < len(profiles):
        return None
    path = Path(profiles[index]["source"])
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        raw = {}
    if isinstance(raw, list):
        raw = {"name": profiles[index]["name"], "cookies": profiles[index]["cookies"]}
    if not isinstance(raw, dict):
        raw = {}
    if "cookies" not in raw:
        raw = {"name": profiles[index]["name"], "cookies": raw}
    if "name" in data:
        raw["name"] = str(data["name"])[:80]
    if "device_id" in data:
        raw["device_id"] = str(data["device_id"])[:80]
    if "cookies" in data:
        if not isinstance(data["cookies"], dict) or not data["cookies"]:
            raise ValueError("cookies must be a non-empty object")
        raw["cookies"] = data["cookies"]
    path.write_text(json.dumps(raw, indent=2), encoding="utf-8")
    invalidate_cookie_cache()
    return cookie_profiles_public()


def delete_cookie_profile(index: int) -> list[dict] | None:
    profiles = read_cookie_profiles()
    if not 0 <= index < len(profiles):
        return None
    path = Path(profiles[index]["source"])
    if path.resolve() == COOKIES_PATH.resolve():
        # Keep the base file but clear its secrets instead of deleting it.
        path.write_text(
            json.dumps({"name": "cookie-1", "cookies": {}}, indent=2), encoding="utf-8"
        )
    else:
        path.unlink(missing_ok=True)
    invalidate_cookie_cache()
    app = globals().get("STATE")
    if app is not None:
        with app.lock:
            for acc in app.accounts.values():
                current = acc.get("cookie_profile")
                if current == index:
                    acc["cookie_profile"] = 0
                elif isinstance(current, int) and current > index:
                    acc["cookie_profile"] = current - 1
        app.save()
    return cookie_profiles_public()


class AppState:
    def __init__(self):
        self.lock = threading.RLock()
        self.storage = StateStorage(STATE_DB_PATH)
        self.subscribers: set[queue.Queue] = set()
        self.logs = deque(maxlen=600)
        self.accounts: dict[str, dict] = {}
        self.order: list[str] = []
        self.jobs: dict[str, RecordingJob] = {}
        self.settings: dict = dict(DEFAULT_SETTINGS)
        self.stats: dict[str, dict] = {}
        self.sessions_log: list[dict] = []
        self._checking: set[str] = set()
        self._check_all_running = False
        self._last_manual_check_all = 0.0
        self._next_check: dict[str, float] = {}
        self._check_backoff: dict[str, int] = {}
        self._manual_stop: set[str] = set()
        self._cycle_count = 0
        self._watcher: threading.Thread | None = None
        self._stop_watcher = threading.Event()
        self._load()
        self._start_watcher()

    # ------------------------------------------------------- pacing / identity
    def _pacer(self):
        """One process-wide pacer, rebuilt only when pacing settings change."""
        return _cached(
            _PACER_CACHE, _settings_signature(self.settings, _PACING_KEYS),
            lambda: _build_pacer(self.settings),
        )

    def _profile(self):
        """One process-wide browser profile for every outbound client."""
        return _cached(
            _PROFILE_CACHE, _settings_signature(self.settings, _FINGERPRINT_KEYS),
            lambda: _build_profile(self.settings),
        )

    def _api_extras(self) -> dict:
        """Optional kwargs for newer TikTokAPI/LiveInfoFetcher signatures."""
        extras = {}
        profile = self._profile()
        if profile is not None:
            extras["profile"] = profile
        pacer = self._pacer()
        if pacer is not None:
            extras["pacing"] = pacer
        return extras

    def _live_fetcher(self, **kwargs):
        return _PacedLiveInfoFetcher(**kwargs, **self._api_extras())

    def _poll_interval(self) -> int:
        try:
            return max(65, int(self.settings.get("poll_interval", 90) or 90))
        except (TypeError, ValueError):
            return 65

    def _max_detect_delay(self) -> float:
        return max(65.0, _number(self.settings.get("max_detect_delay_s"), 120.0))

    def _phase_offset(self, name: str) -> float:
        """Stable [0,1) offset so accounts don't poll on wall-clock boundaries."""
        pacer = self._pacer()
        if pacer is not None:
            try:
                return float(pacer.phase_offset(name)) % 1.0
            except Exception:
                pass
        digest = hashlib.sha256(str(name).encode("utf-8", "replace")).digest()
        return int.from_bytes(digest[:8], "big") / float(1 << 64)

    def _ensure_initial_phases(self):
        """Give newly seen accounts a random phase within one poll interval."""
        if not self.settings.get("phase_spread", True):
            return
        with self.lock:
            interval = self._poll_interval()
            now = time.time()
            for name in self.order:
                if name in self.accounts and self._next_check.get(name, 0) <= 0:
                    self._next_check[name] = now + self._phase_offset(name) * interval

    def _paced_delay(self, delay, acc: dict) -> float:
        """Apply pacer jitter while preserving the floor and offline multipliers.

        ``next_delay`` clamps to its (short) jitter window, so when the caller's
        base is longer we use the pacer result as an *additional* jitter rather
        than letting it shorten an offline backoff. Live/auto-record accounts
        are always capped by ``max_detect_delay_s``.
        """
        base = max(65.0, _number(delay, 65.0))
        kind = "live" if acc.get("auto_record") else "api"
        pacer = self._pacer()
        if pacer is not None:
            try:
                paced = float(pacer.next_delay(base, kind))
            except Exception:
                paced = base + random.uniform(0, 10)
            floor = max(0.0, _number(self.settings.get("jitter_min_s"), 3.0))
            delay = paced if paced >= base else base + max(0.0, paced - floor)
        else:
            delay = base + random.uniform(0, 10)
        delay = max(65.0, delay)
        if acc.get("auto_record"):
            delay = min(delay, self._max_detect_delay())
        return delay

    # ------------------------------------------------------------- persistence
    @staticmethod
    def _migrate(raw: dict) -> dict:
        """Upgrade persisted state to the current schema version.

        Version 1 is the baseline. Future schema changes should be applied
        here, in ascending order, before the data is handed to _load().
        """
        try:
            version = int(raw.get("schema_version") or 1)
        except (TypeError, ValueError):
            version = 1
        # Normalise an invalid/missing version so future migrations can rely
        # on this field being an int.
        raw["schema_version"] = version
        # if version < 2:
        #     ... migrate v1 -> v2 ...
        return raw

    def _load(self):
        """Load from the embedded database, migrating legacy JSON once.

        Existing installations have a gui_state.json with accounts/settings.
        On the first run after upgrading we import it into SQLite, leaving the
        original file untouched as a backup, and never write JSON again.
        """
        try:
            raw = self.storage.load() or {}
        except Exception:
            raw = {}
        # A fresh database may still return an empty-but-structured payload.
        # Only import the legacy JSON when the database has no real data.
        if not any(raw.get(key) for key in ("accounts", "order", "settings")):
            try:
                raw = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            except Exception:
                raw = {}
            if raw:
                try:
                    self.storage.save(self._migrate(dict(raw)))
                except Exception:
                    pass
        raw = self._migrate(raw)
        for k, v in (raw.get("settings") or {}).items():
            if k in DEFAULT_SETTINGS:
                self.settings[k] = v
        for acc in raw.get("accounts") or []:
            name = str(acc.get("username") or "").lower()
            if not name:
                continue
            self.accounts[name] = {
                "username": acc.get("username") or name,
                "auto_record": bool(acc.get("auto_record")),
                "added": acc.get("added") or time.time(),
                "live": False,
                "viewers": 0,
                "likes": 0,
                "title": "",
                "nickname": "",
                "avatar": "",
                "cover": "",
                "room_id": str(acc.get("room_id") or ""),
                "streams": [],
                "last_checked": 0,
                "error": "",
                "recording": False,
                "cookie_profile": acc.get("cookie_profile"),
                "tags": list(acc.get("tags") or []),
                "notes": str(acc.get("notes") or ""),
                "priority": int(acc.get("priority") or 0),
            }
        self.order = [
            n for n in (raw.get("order") or []) if n in self.accounts
        ] or list(self.accounts.keys())
        profile_count = len(read_cookie_profiles())
        for index, name in enumerate(self.order):
            if self.accounts[name].get("cookie_profile") is None:
                self.accounts[name]["cookie_profile"] = index % max(1, profile_count)
        self.stats = raw.get("stats") or {}
        self.sessions_log = list(raw.get("sessions_log") or [])[-200:]
        self.settings["poll_interval"] = max(
            65, int(self.settings.get("poll_interval", 90) or 90)
        )
        for name in self.accounts:
            self.stats.setdefault(name, {"samples": [], "sessions": 0, "seconds": 0.0})
        self.log("info", "State loaded.")

    def _payload(self) -> dict:
        """Current state in the storage schema (also used for JSON backups)."""
        with self.lock:
            return {
                "schema_version": 1,
                "settings": dict(self.settings),
                "order": list(self.order),
                "stats": {
                    k: v for k, v in self.stats.items() if k in self.accounts
                },
                "sessions_log": list(self.sessions_log[-200:]),
                "accounts": [
                    {
                        "username": a["username"],
                        "auto_record": a["auto_record"],
                        "added": a["added"],
                        "room_id": a.get("room_id") or "",
                        "cookie_profile": a.get("cookie_profile"),
                        "tags": a.get("tags", []),
                        "notes": a.get("notes", ""),
                        "priority": a.get("priority", 0),
                    }
                    for a in self.accounts.values()
                ],
            }

    def save(self):
        """Persist atomically through the embedded SQLite store."""
        try:
            self.storage.save(self._payload())
        except Exception:
            # A storage error must never take down a recording session.
            pass

    def export_json(self) -> str:
        """Human-readable JSON snapshot for the backup endpoint."""
        try:
            return json.dumps(self._payload(), indent=2, ensure_ascii=False)
        except Exception:
            return "{}"

    # ----------------------------------------------------------------- events
    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=500)
        with self.lock:
            self.subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue):
        with self.lock:
            self.subscribers.discard(q)

    def broadcast(self, kind: str, payload: dict | None = None):
        msg = {"type": kind, "ts": time.time()}
        if payload:
            msg.update(payload)
        with self.lock:
            subs = list(self.subscribers)
        for q in subs:
            try:
                q.put_nowait(msg)
            except Exception:
                pass

    def log(self, level: str, message: str):
        entry = {
            "ts": time.time(),
            "level": level,
            "message": str(message),
        }
        self.logs.append(entry)
        self.broadcast("log", {"log": entry})

    def _notify(self, title: str, message: str, kind: str, enabled_key: str):
        """Send an optional webhook notification for a notable event."""
        if not self.settings.get(enabled_key, True):
            return
        notify_async(
            str(self.settings.get("webhook_url") or ""),
            title,
            message,
            kind,
        )

    # ----------------------------------------------------------------- accounts
    def public_account(self, name: str) -> dict | None:
        key = name.lower()
        a = self.accounts.get(key)
        if not a:
            return None
        job = self.jobs.get(key)
        running = bool(job and job.is_running())
        status = job.stats.status if job else "idle"
        if not running and status in ("starting", "recording", "stopping", "converting"):
            # the worker is gone — never keep reporting a live status
            status = "stopped"
        return {
            "username": a["username"],
            "auto_record": a["auto_record"],
            "live": a["live"],
            "viewers": a["viewers"],
            "likes": a["likes"],
            "title": a["title"],
            "nickname": a["nickname"],
            "avatar": a["avatar"],
            "cover": a["cover"],
            "room_id": a["room_id"],
            "streams": a["streams"],
            "last_checked": a["last_checked"],
            "error": a["error"],
            "recording": running and status in ("starting", "recording"),
            "elapsed": round(job.stats.elapsed, 1) if job else 0,
            "bytes": job.stats.bytes_written if job else 0,
            "job_status": status,
            "cookie_profile": a.get("cookie_profile"),
            # The account details editor reads these from every public payload.
            "tags": a.get("tags", []),
            "notes": a.get("notes", ""),
            "priority": a.get("priority", 0),
        }

    def accounts_public(self) -> list[dict]:
        with self.lock:
            return [
                self.public_account(n)
                for n in self.order
                if n in self.accounts
            ]

    def _insert_account(self, username: str) -> tuple[dict | None, bool]:
        """Parse and insert ``username``, returning ``(public, created)``.

        ``created`` is decided under the same lock that performs the insert, so
        concurrent adds of the same creator cannot both report that they
        created it (the network work in parse_input happens before the lock).
        """
        parsed = LiveInfoFetcher.parse_input(username)
        name = parsed["username"]
        if not name and parsed["url"]:
            # Short links (vm.tiktok.com/...) have no @username in the URL;
            # follow the redirect once to find the creator.
            try:
                cookie_profile = _cookie_profile(None)
                info = self._live_fetcher(
                    proxy=self.settings.get("proxy") or None,
                    cookies=cookie_profile["cookies"],
                    device_id=cookie_profile["device_id"],
                    use_tikrec=bool(self.settings.get("use_tikrec", True)),
                ).fetch(live_url=parsed["url"])
                name = info.username or ""
            except Exception:
                name = ""
        if not name:
            return None, False
        key = name.lower()
        with self.lock:
            if key in self.accounts:
                return self.public_account(key), False
            self.accounts[key] = {
                "username": name,
                "auto_record": False,
                "added": time.time(),
                "live": False,
                "viewers": 0,
                "likes": 0,
                "title": "",
                "nickname": "",
                "avatar": "",
                "cover": "",
                "room_id": "",
                "streams": [],
                "last_checked": 0,
                "error": "",
                "recording": False,
                "cookie_profile": len(self.accounts) % max(1, len(read_cookie_profiles())),
                "tags": [],
                "notes": "",
                "priority": 0,
            }
            self.order.append(key)
            self.stats.setdefault(key, {"samples": [], "sessions": 0, "seconds": 0.0})
        self.save()
        self.log("info", f"Added @{name} to the watchlist.")
        self.broadcast("accounts", {"accounts": self.accounts_public()})
        return self.public_account(key), True

    def add_account(self, username: str) -> dict | None:
        """Public add API. Returns only the account (as before)."""
        account, _created = self._insert_account(username)
        return account

    def _wait_for_check(
        self, key: str, timeout: float = _QUICK_ADD_CHECK_WAIT_S
    ) -> bool | None:
        """Wait (bounded) for an in-flight check of ``key`` to finish.

        Returns ``True`` when a check was observed and then actually completed,
        ``False`` when nothing was in flight, and ``None`` when the deadline
        expired while a check was still running. Never holds ``self.lock``
        while sleeping, so check_account can take it itself.
        """
        deadline = time.monotonic() + max(0.0, timeout)
        waited = False
        while True:
            with self.lock:
                busy = key in self._checking
            if not busy:
                return True if waited else False
            waited = True
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.05)

    def _checked_account(self, username: str) -> dict | None:
        """Run check_account synchronously, but with a hard wall-clock bound.

        check_account is deliberately run on a daemon worker so a hung
        third-party call can never hold the HTTP handler open indefinitely.
        The caller still blocks until the check finishes (or times out), so the
        result is resolved before it is returned to the UI. Exceptions are
        re-raised here and handled by quick_add_and_resolve; check_account's own
        broadcasts (account/stats/log) are left completely untouched.

        ``wait_for_check=True`` makes check_account reuse an already in-flight
        check (waiting for it to finish) instead of returning a stale guard
        snapshot or starting a competing network request.
        """
        outcome: dict = {}

        def worker():
            try:
                outcome["account"] = self.check_account(
                    username, wait_for_check=True
                )
            except Exception as exc:
                outcome["error"] = exc

        thread = threading.Thread(
            target=worker, daemon=True, name="quick-add-check"
        )
        thread.start()
        thread.join(max(0.0, _QUICK_ADD_CHECK_TIMEOUT_S))
        if thread.is_alive():
            raise TimeoutError("live status check timed out")
        if "error" in outcome:
            raise outcome["error"]
        return outcome.get("account")

    def quick_add_and_resolve(self, username: str) -> tuple[dict | None, bool, str | None]:
        """Add an account and resolve its live status in a single call.

        Returns ``(public_account, added, error)``. ``error`` is ``None`` when
        the status was resolved and a short, human-readable message when the
        check failed. Internal exception text/paths are never returned.
        """
        # ``created`` is determined under the insert lock, so two simultaneous
        # adds of the same name cannot both claim to have created the account.
        account, added = self._insert_account(username)
        if not account:
            return None, False, None
        key = str(account.get("username") or "").lower()

        # check_account runs in wait mode: a scheduled poll or another
        # simultaneous quick-add that is already resolving this creator is
        # awaited and its finished snapshot reused. No competing check is
        # launched, so no extra full-check is counted and the returned payload
        # always reflects a completed check (or an explicit failure).
        check_failed = False
        try:
            resolved = self._checked_account(account["username"])
        except Exception:
            # Raised by check_account (or raised by our timeout guard): the
            # account is still added, but its status could not be resolved.
            resolved = None
            check_failed = True
        if not resolved:
            resolved = self.public_account(key) or dict(account)

        result = dict(resolved)
        if check_failed or str(result.get("error") or ""):
            # Public payloads can carry raw fetcher/exception text; replace it
            # with a safe message before handing the account to the UI.
            result["error"] = _QUICK_ADD_ERROR
            return result, added, _QUICK_ADD_ERROR
        return result, added, None

    def remove_account(self, name: str):
        key = name.lower()
        job = self.jobs.get(key)
        if job and job.is_running():
            job.stop()
        with self.lock:
            self.accounts.pop(key, None)
            self.jobs.pop(key, None)
            self.stats.pop(key, None)
            self._manual_stop.discard(key)
            self.order = [n for n in self.order if n != key]
        self.save()
        self.broadcast("accounts", {"accounts": self.accounts_public()})

    def set_auto_record(self, name: str, value: bool):
        key = name.lower()
        with self.lock:
            if key in self.accounts:
                self.accounts[key]["auto_record"] = bool(value)
        self.save()
        self.broadcast("accounts", {"accounts": self.accounts_public()})

    def update_account(self, name: str, data: dict):
        key = name.lower()
        with self.lock:
            account = self.accounts.get(key)
            if not account:
                return None
            if "tags" in data:
                values = data["tags"] if isinstance(data["tags"], list) else []
                account["tags"] = [str(v).strip()[:40] for v in values if str(v).strip()][:20]
            if "notes" in data:
                account["notes"] = str(data["notes"] or "")[:2000]
            if "priority" in data:
                account["priority"] = max(0, min(100, int(data["priority"] or 0)))
        self.save()
        self.broadcast("accounts", {"accounts": self.accounts_public()})
        return self.public_account(key)

    def reorder(self, order: list[str]):
        with self.lock:
            keys = [str(n).lower() for n in order]
            self.order = [k for k in keys if k in self.accounts]
            for k in self.accounts:
                if k not in self.order:
                    self.order.append(k)
        self.save()
        self.broadcast("accounts", {"accounts": self.accounts_public()})

    # ------------------------------------------------------------------- check
    def check_account(
        self,
        name: str,
        respect_schedule: bool = False,
        wait_for_check: bool = False,
    ) -> dict | None:
        """Check a creator's live status.

        When ``wait_for_check`` is set (quick-add mode), an already in-flight
        check for the same key is awaited and its finished snapshot returned
        instead of a stale guard snapshot or a competing network request. A
        no-op never counts as a full check.
        """
        key = name.lower()
        while True:
            if wait_for_check:
                outcome = self._wait_for_check(key, _QUICK_ADD_CHECK_WAIT_S)
                if outcome is None:
                    raise TimeoutError("live status check timed out")
                if outcome is True:
                    # A real check finished while we waited: reuse its result.
                    return self.public_account(key)
            with self.lock:
                acc = self.accounts.get(key)
                if not acc:
                    return None
                if respect_schedule and time.time() < self._next_check.get(key, 0):
                    return self.public_account(key)
                if key in self._checking:
                    if wait_for_check:
                        # A check started between the wait and taking the lock;
                        # loop so we wait for that one rather than go stale.
                        continue
                    return self.public_account(key)
                self._checking.add(key)
            break
        # Count only checks that actually perform a network request, so the
        # "Full checks" metric (and the savings estimate) stays honest.
        bump("checks_full")
        try:
            cookie_profile = _cookie_profile(acc.get("cookie_profile"))
            cookies = cookie_profile["cookies"]
            room_id = acc.get("room_id") or None
            if room_id and time.time() - float(acc.get("_room_resolved_at") or 0) > 86400:
                # Re-resolve once a day in case the creator changed rooms.
                room_id = None
            info = self._live_fetcher(
                proxy=self.settings.get("proxy") or None,
                cookies=cookies,
                device_id=cookie_profile["device_id"],
                use_tikrec=bool(self.settings.get("use_tikrec", True)),
            ).fetch(
                username=acc["username"],
                room_id=room_id,
            )
            # Stream URLs came from the same payload as the live state; no
            # extra room/info request is needed here.
            streams = list(info.streams) if info.is_live else []
            with self.lock:
                was_live = bool(acc.get("live"))
                acc.update(
                    {
                        "live": bool(info.is_live),
                        "viewers": info.viewers or 0,
                        "likes": info.likes or 0,
                        "title": info.title or "",
                        "nickname": info.nickname or "",
                        "avatar": info.avatar_url or "",
                        "cover": info.cover_url or "",
                        "room_id": info.room_id or acc.get("room_id") or "",
                        "streams": streams,
                        "last_checked": time.time(),
                        "error": "" if info.is_live else (info.error or ""),
                    }
                )
                if info.username:
                    acc["username"] = info.username
                if info.room_id:
                    acc["_room_resolved_at"] = time.time()
                if not info.is_live:
                    # a new live session may be recorded again by auto-record
                    self._manual_stop.discard(key)
                self._sample(key, info.viewers or 0, info.is_live)
                if info.is_live:
                    acc["_offline_streak"] = 0
                else:
                    acc["_offline_streak"] = int(acc.get("_offline_streak") or 0) + 1

                base = self._poll_interval()
                if info.error:
                    backoff = min(self._check_backoff.get(key, 0) + 1, 5)
                    self._check_backoff[key] = backoff
                    delay = min(base * (2 ** backoff), 15 * 60)
                else:
                    self._check_backoff[key] = 0
                    delay = base
                    if self.settings.get("rate_saver", True) and not info.is_live:
                        # Offline accounts need far fewer checks; live accounts
                        # keep the normal poll interval for fast go-live alerts.
                        streak = int(acc.get("_offline_streak") or 0)
                        mult = 8 if streak >= 20 else 4 if streak >= 10 else 2 if streak >= 5 else 1
                        cap = max(base, int(self.settings.get("offline_backoff_max") or 900))
                        delay = min(base * mult, cap)
                self._next_check[key] = time.time() + self._paced_delay(delay, acc)
                became_live = bool(
                    info.is_live
                    and not was_live
                    and self.settings.get("notify_all_live")
                )
            state_word = "LIVE" if info.is_live else "offline"
            self.log(
                "success" if info.is_live else "info",
                f"@{acc['username']} is {state_word}"
                + (f" · {info.viewers:,} watching" if info.is_live else ""),
            )
            self.broadcast("account", {"account": self.public_account(key)})
            if became_live:
                username = acc.get("username", key)
                message = f"@{username} just went live."
                self.log("success", message)
                self._notify(
                    "TikTok LIVE",
                    f"{message} {info.title or ''}".strip(),
                    "live",
                    "notify_on_live",
                )
                self.broadcast(
                    "live_notification",
                    {
                        "username": username,
                        "title": info.title or "TikTok LIVE",
                        "viewers": info.viewers or 0,
                        "message": message,
                    },
                )
            self.broadcast("stats", {"stats": self.stats_public()})
            return self.public_account(key)
        except Exception as e:
            with self.lock:
                acc["error"] = str(e)
                backoff = min(self._check_backoff.get(key, 0) + 1, 5)
                self._check_backoff[key] = backoff
                base = self._poll_interval()
                delay = min(base * (2 ** backoff), 15 * 60)
                self._next_check[key] = time.time() + self._paced_delay(delay, acc)
            self.log("error", f"Check failed for @{acc['username']}: {e}")
            return self.public_account(key)
        finally:
            with self.lock:
                self._checking.discard(key)

    def _sample(self, key: str, viewers: int, live: bool):
        s = self.stats.setdefault(key, {"samples": [], "sessions": 0, "seconds": 0.0})
        s.setdefault("samples", [])
        if live:
            s["samples"].append([int(time.time()), int(viewers or 0)])
            s["samples"] = s["samples"][-720:]

    def mark_offline(self, name: str):
        """Cheap offline update from a batch gate — no room/info request."""
        key = name.lower()
        bump("batch_offline")
        with self.lock:
            acc = self.accounts.get(key)
            if not acc or key in self._checking:
                return
            acc["live"] = False
            acc["viewers"] = 0
            acc["likes"] = 0
            acc["streams"] = []
            acc["last_checked"] = time.time()
            acc["error"] = ""
            acc["_offline_streak"] = int(acc.get("_offline_streak") or 0) + 1
            base = max(65, int(self.settings.get("poll_interval", 90) or 90))
            if self.settings.get("rate_saver", True):
                streak = acc["_offline_streak"]
                mult = 8 if streak >= 20 else 4 if streak >= 10 else 2 if streak >= 5 else 1
                cap = max(base, int(self.settings.get("offline_backoff_max") or 900))
                delay = min(base * mult, cap)
            else:
                delay = base
            self._next_check[key] = time.time() + self._paced_delay(delay, acc)
            public = self.public_account(key)
        self.broadcast("account", {"account": public})

    def _batch_gate(self, names: list[str], cycle: int) -> list[str]:
        """Use one batched check_alive call to skip full checks for offline rooms.

        Returns the subset of names that still need a full room/info check.
        """
        if not (self.settings.get("rate_saver", True) and names):
            return names
        # Periodic full sweep catches false negatives from the cheap gate.
        if cycle % 10 == 0:
            bump("batch_full_sweep")
            return names

        candidates: list[tuple[str, str]] = []
        excluded: set[str] = set()
        for name in names:
            account = self.accounts.get(name, {})
            job = self.jobs.get(name)
            if job and job.is_running():
                bump("batch_skipped_recording")
                excluded.add(name)  # the stream itself is the liveness signal
                continue
            if self._next_check.get(name, 0) > time.time():
                bump("batch_skipped_scheduled")
                excluded.add(name)  # already backed off; no request needed
                continue
            if account.get("live") or not account.get("room_id"):
                continue  # live accounts need a full check to detect stream end
            candidates.append((name, str(account["room_id"])))
        if not candidates:
            return [name for name in names if name not in excluded]

        try:
            from core.tiktok_api import TikTokAPI

            kwargs = dict(
                proxy=self.settings.get("proxy") or None,
                cookies=None,
                device_id=None,
                use_tikrec=False,
            )
            extras = self._api_extras()
            try:
                gate = TikTokAPI(**kwargs, **extras)
            except TypeError:
                gate = TikTokAPI(**kwargs)
            alive = gate.check_alive_batch([rid for _name, rid in candidates])
        except Exception as e:
            self.log("warn", f"Batch gate failed — falling back to full checks: {e}")
            return names

        bump("batch_candidates", len(candidates))
        skipped: set[str] = set()
        for name, room_id in candidates:
            if room_id not in alive:
                skipped.add(name)
                self.mark_offline(name)
        bump("batch_skipped", len(skipped))
        excluded.update(skipped)
        return [name for name in names if name not in excluded]

    def _check_all_cycle(self, automatic: bool = False, cycle: int | None = None):
        """Check accounts in small staggered batches with bounded concurrency."""
        with self.lock:
            if self._check_all_running:
                return False
            self._check_all_running = True
            names = list(self.order)
            if cycle is None:
                self._cycle_count += 1
                cycle = self._cycle_count
            else:
                self._cycle_count = max(self._cycle_count, int(cycle))
            try:
                concurrency = max(
                    1, min(8, int(self.settings.get("check_concurrency") or 3))
                )
            except (TypeError, ValueError):
                concurrency = 3
            min_gap_s = max(
                0.0, _number(self.settings.get("min_request_gap_ms"), 500)
            ) / 1000.0
            jitter_s = max(
                0.0, _number(self.settings.get("gap_jitter_ms"), 700)
            ) / 1000.0
            adaptive = 1.0
            pacer = self._pacer()
            if pacer is not None:
                try:
                    adaptive = max(0.5, min(2.0, float(pacer.adaptive_factor())))
                except Exception:
                    adaptive = 1.0

        if automatic:
            # Every tenth cycle is a full sweep (gate disabled); ordinary ticks
            # only touch accounts whose own next deadline has arrived.
            if cycle % 10 != 0:
                now = time.time()
                names = [
                    name for name in names
                    if self._next_check.get(name, 0) <= now
                ]
            if not names:
                with self.lock:
                    self._check_all_running = False
                return True
            names = self._batch_gate(names, cycle)
            if not names:
                with self.lock:
                    self._check_all_running = False
                return True

        # A slower/adaptive pacer shrinks batches; it never grows them past the
        # configured concurrency or reduces spacing below the minimum gap.
        batch_size = concurrency
        if adaptive > 1.05:
            batch_size = max(1, int(concurrency / adaptive))
        step = max(min_gap_s, (min_gap_s + jitter_s) * adaptive)

        # A fresh bounded pool per cycle lets the setting take effect live and
        # guarantees we never burst more than N concurrent checks.
        executor = ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="chk")
        try:
            for start in range(0, len(names), batch_size):
                batch = names[start:start + batch_size]
                if self._stop_watcher.is_set():
                    break
                futures = {}
                for index, name in enumerate(batch):
                    # Task i starts roughly i * step seconds after the batch
                    # began instead of all accounts hitting the API together.
                    if index and self._stop_watcher.wait(step):
                        break
                    futures[executor.submit(self.check_account, name, automatic)] = name
                for future in futures:
                    if self._stop_watcher.is_set():
                        break
                    name = futures[future]
                    try:
                        result = future.result()
                    except Exception:
                        result = None
                    if (
                        automatic
                        and result
                        and result.get("live")
                        and self.accounts.get(name, {}).get("auto_record")
                        and not result.get("recording")
                    ):
                        self.start_recording(name, automatic=True)
                if start + batch_size < len(names):
                    gap = None
                    if pacer is not None:
                        try:
                            gap = float(pacer.next_gap("check-cycle"))
                        except Exception:
                            gap = None
                    if not gap or gap < step:
                        gap = random.uniform(1.5, 3.0) * adaptive
                    gap = min(max(gap, step), 30.0)
                    if self._stop_watcher.wait(gap):
                        break
            return True
        finally:
            # Wait for already-started checks before releasing the gate;
            # otherwise a new pool can overlap with the previous one.
            executor.shutdown(wait=True, cancel_futures=True)
            with self.lock:
                self._check_all_running = False

    def check_all(self):
        with self.lock:
            remaining = 65 - (time.time() - self._last_manual_check_all)
            if remaining > 0 or self._check_all_running:
                return False
            self._last_manual_check_all = time.time()
        threading.Thread(
            target=self._check_all_cycle,
            kwargs={"automatic": False},
            daemon=True,
            name="check-all",
        ).start()
        return True

    # --------------------------------------------------------------- recording
    def start_recording(self, name: str, automatic: bool = False) -> dict | None:
        key = name.lower()
        with self.lock:
            acc = self.accounts.get(key)
            if not acc:
                return None
            if automatic and key in self._manual_stop:
                # the user stopped this session on purpose — leave it alone
                return self.public_account(key)
            self._manual_stop.discard(key)
            existing = self.jobs.get(key)
            if existing:
                if existing.is_running():
                    return self.public_account(key)
                # a finished job from an earlier session — replace it
                self.jobs.pop(key, None)
            running = sum(1 for j in self.jobs.values() if j.is_running())
            if running >= int(self.settings.get("max_concurrent", 9)):
                self.log("warn", "Concurrent recording limit reached.")
                return self.public_account(key)
            try:
                free = shutil.disk_usage(self.output_folder()).free / (1024 ** 3)
                if free < float(self.settings.get("min_free_gb") or 0):
                    self.log("error", f"Recording blocked: only {free:.1f} GB free.")
                    return self.public_account(key)
            except OSError:
                pass
            cookie_profile = _cookie_profile(acc.get("cookie_profile"))
            params = dict(
                username=acc["username"],
                room_id=acc.get("room_id") or None,
                mode="manual",
                # poll_interval is seconds; the recorder's automatic recheck
                # interval is minutes (poll_interval was being passed verbatim).
                automatic_interval=max(5, self._poll_interval() // 60),
                output_dir=self.settings.get("output_dir") or "",
                proxy=self.settings.get("proxy") or None,
                cookies=cookie_profile["cookies"],
                device_id=cookie_profile["device_id"],
                bitrate=self.settings.get("bitrate") or None,
                ffmpeg_path=self.settings.get("ffmpeg_path") or "ffmpeg",
                use_telegram=bool(self.settings.get("telegram")),
                use_tikrec=bool(self.settings.get("use_tikrec", True)),
                min_free_gb=float(self.settings.get("min_free_gb") or 0),
                encoder=str(self.settings.get("encoder") or "auto"),
                duration=int(self.settings.get("max_recording_seconds") or 0) or None,
            )
            # Share the same browser identity and pacer with every API client.
            params.update(self._api_extras())
            job = RecordingJob(**params)
            job.on_event = lambda kind, payload, _k=key, _j=job: self._on_job_event(_k, kind, payload, _j)
            job.on_stats = lambda stats, _k=key, _j=job: self._on_job_stats(_k, stats, _j)
            self.jobs[key] = job
            acc["recording"] = True
            # Start before releasing the lock: a concurrent stop must never see
            # a registered job that is not running yet and discard it.
            job.start()
        self.log("info", f"Recording started for @{acc['username']}.")
        self.broadcast("job", {"username": acc["username"], "job": asdict(job.stats)})
        self.broadcast("accounts", {"accounts": self.accounts_public()})
        self._notify(
            "Recording started",
            f"@{acc['username']} is now recording.",
            "start",
            "notify_on_start",
        )
        return self.public_account(key)

    def stop_recording(self, name: str):
        key = name.lower()
        with self.lock:
            job = self.jobs.get(key)
            acc = self.accounts.get(key) or {}
            if not job:
                return
            if not job.is_running():
                # dead job that never cleaned up — drop it and clear the flag
                self.jobs.pop(key, None)
                if key in self.accounts:
                    self.accounts[key]["recording"] = False
                job = None
            else:
                self._manual_stop.add(key)
                job.request_stop()
        username = acc.get("username", name)
        if job is None:
            self.broadcast("accounts", {"accounts": self.accounts_public()})
            return
        self.log("info", f"Stopping @{username}…")
        self.broadcast("job", {"username": username, "job": asdict(job.stats)})
        self.broadcast("accounts", {"accounts": self.accounts_public()})
        threading.Thread(
            target=self._stop_watchdog, args=(key, job, username), daemon=True
        ).start()

    def _stop_watchdog(self, key: str, job, username: str, timeout: float = 12.0):
        """Make sure a stop really ends the job, even if the network read hangs."""
        thread = getattr(job, "thread", None)
        if thread is not None:
            thread.join(timeout)
        if not job.is_running():
            return
        if job.stats.status == "converting":
            return  # ffmpeg is finishing the file; that is not a hang
        job.stats.status = "stopped"
        job.stats.message = "Stopped"
        with self.lock:
            if self.jobs.get(key) is job:
                self.jobs.pop(key, None)
            if key in self.accounts:
                self.accounts[key]["recording"] = False
        self.log("warn", f"@{username} did not stop cleanly — marked as stopped.")
        self.save()
        self.broadcast("job", {"username": username, "job": asdict(job.stats)})
        self.broadcast("accounts", {"accounts": self.accounts_public()})

    def stop_all(self):
        for key in list(self.jobs):
            self.stop_recording(key)

    def _on_job_stats(self, key: str, stats, job=None):
        if job is not None and self.jobs.get(key) is not job:
            return  # stats from an abandoned job — the current one owns the UI
        self.broadcast(
            "job",
            {
                "username": self.accounts.get(key, {}).get("username", key),
                "job": asdict(stats),
            },
        )

    def _on_job_event(self, key: str, kind: str, payload: dict, job=None):
        acc = self.accounts.get(key) or {}
        current = self.jobs.get(key)
        superseded = job is not None and current is not None and current is not job
        if kind == "log":
            self.log("info", payload.get("message", ""))
        elif kind == "error":
            self.log("error", f"@{acc.get('username', key)}: {payload.get('message', '')}")
        elif kind == "job_ended":
            # Terminal event for an automatic job. Its sessions were already
            # accounted for individually by session_saved.
            with self.lock:
                if key in self.accounts and not superseded:
                    self.accounts[key]["recording"] = False
            self.save()
            self.broadcast("accounts", {"accounts": self.accounts_public()})
            self.broadcast("stats", {"stats": self.stats_public()})
        elif kind in ("finished", "session_saved"):
            # session_saved is one completed session of a still-running
            # automatic job; both need identical accounting/sidecar work.
            stats = payload.get("stats")
            session = None
            with self.lock:
                st = self.stats.setdefault(key, {"samples": [], "sessions": 0, "seconds": 0.0})
                if stats and getattr(stats, "elapsed", 0):
                    st["sessions"] = int(st.get("sessions", 0)) + 1
                    st["seconds"] = float(st.get("seconds", 0)) + float(stats.elapsed)
                    started = float(getattr(stats, "started_at", 0) or 0)
                    ended = time.time()
                    session = {
                        "username": acc.get("username", key),
                        "start": started or (ended - float(stats.elapsed)),
                        "end": ended,
                        "seconds": round(float(stats.elapsed), 1),
                        "status": getattr(stats, "status", ""),
                        "output": getattr(stats, "output_file", "") or "",
                    }
                    self.sessions_log.append(session)
                    self.sessions_log = self.sessions_log[-200:]
                if key in self.accounts and not superseded:
                    self.accounts[key]["recording"] = False
            self.save()
            if session and session["status"] == "done" and session["output"]:
                threading.Thread(
                    target=self.create_recording_sidecar,
                    args=(session["output"], dict(acc), asdict(stats)),
                    daemon=True,
                    name="sidecar",
                ).start()
            if stats and stats.status == "done":
                self.log("success", f"Saved recording for @{acc.get('username', key)}.")
                self._notify(
                    "Recording saved",
                    f"@{acc.get('username', key)}: "
                    f"{Path(getattr(stats, 'output_file', '') or '').name}",
                    "done",
                    "notify_on_finish",
                )
            elif stats and stats.status == "error":
                self._notify(
                    "Recording failed",
                    f"@{acc.get('username', key)}: {getattr(stats, 'message', '')}",
                    "error",
                    "notify_on_error",
                )
            self.broadcast("recordings", {})
            self.broadcast("stats", {"stats": self.stats_public()})
            if not superseded:
                self.broadcast("accounts", {"accounts": self.accounts_public()})

    # ------------------------------------------------------------------- stats
    def stats_public(self) -> dict:
        with self.lock:
            per = {}
            total_seconds = 0.0
            total_sessions = 0
            global_peak = 0
            for key, st in self.stats.items():
                if key not in self.accounts:
                    continue
                seconds = float(st.get("seconds", 0) or 0)
                sessions = int(st.get("sessions", 0) or 0)
                total_seconds += seconds
                total_sessions += sessions
                samples = (st.get("samples") or [])[-240:]
                viewers = [int(s[1]) for s in samples if len(s) > 1]
                peak = max(viewers) if viewers else 0
                global_peak = max(global_peak, peak)
                per[self.accounts.get(key, {}).get("username", key)] = {
                    "samples": samples,
                    "seconds": round(seconds, 1),
                    "sessions": sessions,
                    "peak_viewers": peak,
                    "last_viewers": viewers[-1] if viewers else 0,
                    "sample_count": len(viewers),
                }
            return {
                "total_seconds": round(total_seconds, 1),
                "total_sessions": total_sessions,
                "peak_viewers": global_peak,
                "per_account": per,
                "sessions_log": list(reversed(self.sessions_log[-100:])),
            }

    # -------------------------------------------------------------- recordings
    @staticmethod
    def recording_metadata(path: Path) -> dict:
        """Get duration/fps/size from ffprobe for frame-accurate scrubbing."""
        result = {
            "duration": 0.0,
            "fps": 30.0,
            "frames": 0,
            "width": 0,
            "height": 0,
        }
        app = globals().get("STATE")
        ffmpeg = str(app.settings.get("ffmpeg_path") or "ffmpeg") if app is not None else "ffmpeg"
        probe = ffmpeg if "ffprobe" in Path(ffmpeg).name.lower() else "ffprobe"
        try:
            proc = subprocess.run(
                [
                    probe, "-v", "error", "-select_streams", "v:0",
                    "-show_entries",
                    "stream=width,height,r_frame_rate,avg_frame_rate,nb_frames,duration",
                    "-show_entries", "format=duration",
                    "-of", "json", str(path),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=30,
            )
            data = json.loads(proc.stdout.decode("utf-8", "replace") or "{}")
            stream = (data.get("streams") or [{}])[0]
            result["width"] = int(stream.get("width") or 0)
            result["height"] = int(stream.get("height") or 0)
            result["frames"] = int(stream.get("nb_frames") or 0)
            rate = stream.get("avg_frame_rate") or stream.get("r_frame_rate") or ""
            if "/" in rate:
                num, den = rate.split("/", 1)
                try:
                    fps = float(num) / float(den) if float(den) else 0.0
                    if fps > 0:
                        result["fps"] = round(fps, 4)
                except (TypeError, ValueError):
                    pass
            duration = float(
                stream.get("duration")
                or (data.get("format") or {}).get("duration")
                or 0
            )
            result["duration"] = duration
            if not result["frames"] and duration and result["fps"]:
                result["frames"] = int(duration * result["fps"])
        except Exception:
            pass
        return result

    @staticmethod
    def _read_sidecar(path: Path) -> dict:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def create_recording_sidecar(self, file_path: str, acc: dict, stats: dict):
        """Write a JSON metadata sidecar and a small JPG thumbnail."""
        try:
            path = Path(file_path)
            if not path.is_file() or path.suffix.lower() != ".mp4":
                return
            if not self.safe_recording_path(str(path), must_exist=True):
                return
            data = {
                "username": acc.get("username") or stats.get("username") or "",
                "title": acc.get("title") or "",
                "nickname": acc.get("nickname") or "",
                "room_id": acc.get("room_id") or "",
                "viewers": acc.get("viewers") or 0,
                "likes": acc.get("likes") or 0,
                "recorded_at": stats.get("started_at") or time.time(),
                # Prefer the real media duration: wall-clock elapsed includes
                # startup/reconnect gaps and disagrees with the MP4 timeline.
                "duration": (
                    self.recording_metadata(path).get("duration")
                    or stats.get("elapsed") or 0
                ),
                "bytes": path.stat().st_size,
                "file": path.name,
            }
            path.with_suffix(".json").write_text(
                json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            thumb = path.with_suffix(".jpg")
            ffmpeg = str(self.settings.get("ffmpeg_path") or "ffmpeg")
            subprocess.run(
                [
                    ffmpeg, "-y", "-loglevel", "error", "-ss", "1", "-i", str(path),
                    "-frames:v", "1", "-vf", "scale=320:-2", "-q:v", "4", str(thumb),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=120,
            )
            self.log("info", f"Saved metadata and thumbnail for {path.name}.")
            self.broadcast("recordings", {})
        except Exception as e:
            self.log("warn", f"Could not save recording metadata: {e}")

    @staticmethod
    def _is_faststart(path: Path) -> bool:
        """Return True when the MP4 moov index appears before mdat.

        Reading only box headers keeps this cheap even for multi-GB files.
        Files without moov before mdat cannot be seeked by browsers until the
        whole file is downloaded.
        """
        try:
            size = path.stat().st_size
            with path.open("rb") as fh:
                off = 0
                while off + 8 <= size and off < 8 * 1024 * 1024:
                    fh.seek(off)
                    head = fh.read(8)
                    if len(head) < 8:
                        break
                    box_size = int.from_bytes(head[:4], "big")
                    typ = head[4:8]
                    if box_size == 1:
                        ext = fh.read(8)
                        if len(ext) < 8:
                            break
                        box_size = int.from_bytes(ext, "big")
                    if box_size < 8:
                        break
                    if typ == b"moov":
                        return True
                    if typ == b"mdat":
                        return False
                    off += box_size
            return False
        except OSError:
            return False

    def optimize_recording(self, value: str) -> bool:
        """Remux an MP4 with faststart so it can be seeked immediately."""
        path = self.safe_recording_path(value, must_exist=True)
        if not path or path.suffix.lower() != ".mp4":
            return False
        if self._is_faststart(path):
            return True
        tmp = path.with_name(path.stem + ".faststart.tmp.mp4")
        try:
            ffmpeg = str(self.settings.get("ffmpeg_path") or "ffmpeg")
            cmd = [
                ffmpeg, "-y", "-loglevel", "error", "-i", str(path),
                "-c", "copy", "-movflags", "+faststart", str(tmp),
            ]
            proc = subprocess.run(
                cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=1800
            )
            if proc.returncode != 0 or not tmp.exists() or tmp.stat().st_size < 1024:
                detail = (proc.stderr or b"").decode("utf-8", "replace")[-400:]
                raise RuntimeError(detail or "ffmpeg failed")
            tmp.replace(path)
            self.log("success", f"Optimized {path.name} for seeking.")
            self.broadcast("recordings", {})
            return True
        except Exception as e:
            self.log("error", f"Could not optimize {path.name}: {e}")
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
            return False

    def repair_timestamps(self, value: str) -> bool:
        """Re-encode an existing recording onto a continuous timeline.

        Needed for files captured before FLV timestamp normalization: they
        contain multi-hour timestamp jumps that show as a frozen frame.
        """
        path = self.safe_recording_path(value, must_exist=True)
        if not path or path.suffix.lower() != ".mp4":
            return False
        tmp = path.with_name(path.stem + ".repair.tmp.mp4")
        try:
            ffmpeg = str(self.settings.get("ffmpeg_path") or "ffmpeg")
            encoder = resolve_encoder(str(self.settings.get("encoder") or "auto"), ffmpeg)
            cmd = [
                ffmpeg, "-y", "-loglevel", "error", "-i", str(path),
                "-vf", "setpts=N/FRAME_RATE/TB", "-af", "asetpts=N/SR/TB",
                *encoder_args(encoder),
                "-c:a", "aac", "-movflags", "+faststart", str(tmp),
            ]
            self.log("info", f"Repairing {path.name} with {encoder} (GPU when available).")
            proc = subprocess.run(
                cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=7200
            )
            if proc.returncode != 0 or not tmp.exists() or tmp.stat().st_size < 1024:
                detail = (proc.stderr or b"").decode("utf-8", "replace")[-500:]
                raise RuntimeError(detail or "ffmpeg failed")
            tmp.replace(path)
            self.log("success", f"Repaired timestamps in {path.name}.")
            self.broadcast("recordings", {})
            return True
        except Exception as e:
            self.log("error", f"Could not repair {path.name}: {e}")
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
            return False

    def optimize_all_recordings(self) -> int:
        """Repair every non-seekable recording; returns the number fixed."""
        fixed = 0
        for rec in self.recordings():
            if not rec.get("faststart") and self.optimize_recording(rec["path"]):
                fixed += 1
        if fixed:
            self.broadcast("recordings", {})
        return fixed

    def recordings(self) -> list[dict]:
        # Match output_folder()/safe_recording_path() so a "~" path resolves the
        # same way everywhere and recordings don't vanish from the UI.
        folder = self.output_folder()
        files: dict[str, dict] = {}
        for base in {folder, ROOT}:
            try:
                if not base.exists():
                    continue
                for p in base.glob("*.mp4"):
                    try:
                        st = p.stat()
                        files[str(p)] = {
                            "name": p.name,
                            "path": str(p),
                            "size": st.st_size,
                            "mtime": st.st_mtime,
                            "status": "completed",
                            "extension": p.suffix.lower(),
                            "faststart": self._is_faststart(p),
                            "metadata": self._read_sidecar(p.with_suffix(".json")),
                            "thumbnail": (
                                f"/api/recordings/thumb?path={quote(str(p))}"
                                if p.with_suffix(".jpg").is_file()
                                else ""
                            ),
                        }
                    except Exception:
                        continue
            except Exception:
                continue
        return sorted(files.values(), key=lambda f: f["mtime"], reverse=True)

    def output_folder(self) -> Path:
        return Path(self.settings.get("output_dir") or ".").expanduser().resolve()

    def safe_recording_path(self, value: str, must_exist: bool = False) -> Path | None:
        try:
            path = Path(value).expanduser().resolve()
            root = self.output_folder()
            allowed = path == root or root in path.parents
            # Recordings made before the output folder was configured land next
            # to the app, but only actual video files count — never state,
            # cookies or other files that happen to live in the project root.
            if not allowed and path.parent == ROOT:
                allowed = path.suffix.lower() == ".mp4"
            if not allowed:
                return None
            if must_exist and not path.is_file():
                return None
            return path
        except (OSError, ValueError):
            return None

    def health_public(self) -> dict:
        folder = self.output_folder()
        try:
            usage = shutil.disk_usage(folder if folder.exists() else folder.parent)
            free, total = usage.free, usage.total
        except OSError:
            free = total = 0
        ffmpeg = str(self.settings.get("ffmpeg_path") or "ffmpeg")
        return {
            "free_bytes": free,
            "total_bytes": total,
            "free_gb": round(free / (1024 ** 3), 2),
            "ffmpeg_available": shutil.which(ffmpeg) is not None,
            "encoder": resolve_encoder(str(self.settings.get("encoder") or "auto"), ffmpeg),
            "recording_jobs": sum(1 for job in self.jobs.values() if job.is_running()),
            "accounts": len(self.accounts),
            "live_accounts": sum(1 for a in self.accounts.values() if a.get("live")),
            "output_dir": str(folder),
        }

    def cleanup_retention(self) -> int:
        days = int(self.settings.get("retention_days") or 0)
        if days <= 0:
            return 0
        cutoff = time.time() - days * 86400
        deleted = 0
        for recording in self.recordings():
            if recording["mtime"] >= cutoff:
                continue
            path = self.safe_recording_path(recording["path"], must_exist=True)
            if path and path.suffix.lower() == ".mp4":
                path.unlink()
                unlink_recording_sidecars(path)
                deleted += 1
        if deleted:
            self.log("info", f"Retention cleanup removed {deleted} recording(s).")
            self.broadcast("recordings", {})
        return deleted

    # ---------------------------------------------------------------- watcher
    def _start_watcher(self):
        def loop():
            started = time.time()
            last_cleanup_cycle = 0
            while not self._stop_watcher.is_set():
                self._ensure_initial_phases()
                interval = self._poll_interval()
                tick = max(1, min(interval, _integer(
                    self.settings.get("scheduler_tick_s"), 10
                )))
                if self._stop_watcher.wait(tick):
                    break
                # Cycles are still one poll interval long, so the every-10th
                # full gate keeps its original ~10*interval cadence even though
                # the scheduler wakes more often to catch individually due
                # accounts (each with its own stable phase).
                cycle = 1 + int((time.time() - started) // interval)
                try:
                    if cycle != last_cleanup_cycle:
                        last_cleanup_cycle = cycle
                        self.cleanup_retention()
                    self._check_all_cycle(automatic=True, cycle=cycle)
                except Exception as e:
                    self.log("warn", f"Watcher error: {e}")
            self.save()

        self._watcher = threading.Thread(target=loop, daemon=True, name="watcher")
        self._watcher.start()

    def shutdown(self):
        self._stop_watcher.set()
        watcher = self._watcher
        if watcher is not None and watcher is not threading.current_thread():
            # Let the watcher finish its own write before we return, so a
            # caller can safely tear down its state directory right after.
            watcher.join(timeout=2.0)
        self.stop_all()
        self.save()
        try:
            # Cached media proxy sessions hold open sockets; release them all
            # when the application shuts down.
            from gui.webapp.stream import close_sessions as _close_media_sessions

            _close_media_sessions()
        except Exception:
            pass
        try:
            self.storage.close()
        except Exception:
            pass


STATE = AppState()
