"""Embedded SQLite persistence for the webapp application state.

This module is the embedded database the app uses to persist the same payload
that used to live in ``gui_state.json``: accounts, settings, per-account stats
and the sessions log.  It is intentionally self-contained and depends only on
the Python standard library, so it can be imported and unit tested without
starting the web server or any of the app's other services.

Persistence model
-----------------
The public API speaks in *payload dicts* with exactly the same keys as the old
JSON file::

    {
        "schema_version": 1,
        "settings": {"key": <json value>, ...},
        "order": ["lowercase-username", ...],
        "stats": {"username": {"samples": [[ts, viewers], ...],
                               "sessions": int, "seconds": float}, ...},
        "sessions_log": [<session dict>, ...],
        "accounts": [{"username", "auto_record", "added", "room_id",
                      "cookie_profile", "tags", "notes", "priority"}, ...],
    }

Internally that payload is normalised into real tables (``meta``, ``settings``,
``accounts``, ``stats``, ``sessions``).  Nested / variable-shape values are
stored as JSON text, so no field is lost and secrets-capable fields such as
``cookie_profile`` are preserved verbatim.

Thread safety and atomicity
---------------------------
``AppState`` calls save() from several worker threads.  A single connection is
opened with ``check_same_thread=False`` and every operation is guarded by an
``RLock``.  save() replaces the whole state inside one ``BEGIN IMMEDIATE``
transaction, so readers never observe a half-written state and concurrent
writers are serialised (no lost writes).

Robustness
----------
``load()`` never raises: a missing, partial, corrupt or unreadable database
yields safe empty defaults (with ``schema_version = 1``).  A corrupt database
file is quarantined (deleted) and recreated on the next operation so future
saves still work.  The schema version is tracked in ``meta.schema_version``;
older versions are upgraded in place and newer versions are read without being
downgraded, leaving room for future migrations.

Integration
-----------
``AppState`` (``src/gui/webapp/state.py``) owns one instance, e.g.::

    self.storage = StateStorage()          # repo-root/gui_state.sqlite3
    raw = self.storage.load()              # in _load(), instead of json/STATE_PATH
    self.storage.save(payload)             # in save(), with the existing payload
    self.storage.close()                   # in shutdown()
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from pathlib import Path

__all__ = [
    "CURRENT_SCHEMA_VERSION",
    "DEFAULT_PATH",
    "StateStorage",
    "default_payload",
]

_LOG = logging.getLogger(__name__)

# state.py resolves the repo root the same way: this file is
# <root>/src/gui/webapp/storage.py.
ROOT = Path(__file__).resolve().parents[3]
DEFAULT_PATH = ROOT / "gui_state.sqlite3"

# Version 1 is the baseline (the payload written by the JSON implementation).
# Bump this and extend _upgrade() when the on-disk layout changes.
CURRENT_SCHEMA_VERSION = 1

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS accounts (
    username   TEXT PRIMARY KEY,
    sort_order INTEGER NOT NULL DEFAULT 0,
    payload    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stats (
    username TEXT PRIMARY KEY,
    payload  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    payload TEXT NOT NULL
);
"""

_KNOWN_KEYS = (
    "schema_version", "settings", "order", "stats", "sessions_log", "accounts",
)


def default_payload() -> dict:
    """Return a fresh, empty payload in the canonical JSON shape."""
    return {
        "schema_version": CURRENT_SCHEMA_VERSION,
        "settings": {},
        "order": [],
        "stats": {},
        "sessions_log": [],
        "accounts": [],
    }


def _encode(value) -> str:
    """JSON-encode a value for storage; never fail on odd app values."""
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return json.dumps(str(value), ensure_ascii=False)


def _decode(text, fallback):
    """JSON-decode a stored value, returning ``fallback`` on any bad data."""
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return fallback


def _version(value) -> int:
    """Normalise a schema version (bad/missing values mean the baseline)."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return CURRENT_SCHEMA_VERSION


class StateStorage:
    """Thread-safe SQLite-backed replacement for ``gui_state.json``.

    Args:
        path: Database file location.  Defaults to ``gui_state.sqlite3`` next
            to the repository's old ``gui_state.json``.  Tests can pass a
            temporary path.

    All public methods are safe to call from multiple threads.  The connection
    is created lazily, so constructing an instance performs no I/O.
    """

    def __init__(self, path=None):
        self._path = Path(path) if path is not None else Path(DEFAULT_PATH)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    # ------------------------------------------------------------------ public
    @property
    def path(self) -> Path:
        """Path to the SQLite database file."""
        return self._path

    def load(self) -> dict:
        """Read the persisted state and return it in the canonical payload shape.

        Missing/corrupt/partial data is ignored and safe defaults are returned
        instead of raising.  Older schema versions are upgraded in place.
        """
        with self._lock:
            try:
                conn = self._open()
                version = self._version(conn)
                self._upgrade(conn, version)
                return self._read_payload(conn)
            except Exception as exc:  # never break app startup over stored state
                _LOG.warning("Could not load state from %s: %s", self._path, exc)
                self._invalidate()
                return default_payload()

    def save(self, payload: dict) -> None:
        """Atomically replace the persisted state with ``payload``.

        Only the known keys are persisted; extra keys are ignored.  The whole
        replacement happens in a single transaction, so a failure rolls back
        and leaves the previously saved state intact.
        """
        with self._lock:
            conn = self._open()
            if not isinstance(payload, dict):
                payload = {}
            try:
                stored_version = self._version(conn)
            except sqlite3.Error:
                stored_version = CURRENT_SCHEMA_VERSION
            # Keep a newer schema marker if one is already on disk: loading
            # future data must not silently downgrade it when the app saves.
            version = max(_version(payload.get("schema_version")), stored_version)

            settings = payload.get("settings")
            settings = settings if isinstance(settings, dict) else {}
            accounts = payload.get("accounts")
            accounts = accounts if isinstance(accounts, list) else []
            order = payload.get("order")
            order = order if isinstance(order, list) else []
            stats = payload.get("stats")
            stats = stats if isinstance(stats, dict) else {}
            sessions = payload.get("sessions_log")
            sessions = sessions if isinstance(sessions, list) else []

            normalised_order = [str(name).lower() for name in order]
            position = {name: i for i, name in enumerate(normalised_order)}

            account_rows = []
            for index, account in enumerate(accounts):
                if not isinstance(account, dict):
                    continue
                username = str(account.get("username") or "").lower()
                if not username:
                    continue
                account_rows.append((
                    username,
                    position.get(username, len(normalised_order) + index),
                    _encode(account),
                ))

            stat_rows = []
            for username, value in stats.items():
                username = str(username).lower()
                if isinstance(value, dict):
                    stat_rows.append((username, _encode(value)))

            session_rows = [
                (_encode(entry),)
                for entry in sessions
                if isinstance(entry, dict)
            ]
            setting_rows = [
                (str(key), _encode(value))
                for key, value in settings.items()
            ]

            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("DELETE FROM settings")
                conn.executemany(
                    "INSERT INTO settings(key, value) VALUES (?, ?)", setting_rows
                )
                conn.execute("DELETE FROM accounts")
                conn.executemany(
                    "INSERT INTO accounts(username, sort_order, payload) "
                    "VALUES (?, ?, ?)",
                    account_rows,
                )
                conn.execute("DELETE FROM stats")
                conn.executemany(
                    "INSERT INTO stats(username, payload) VALUES (?, ?)", stat_rows
                )
                conn.execute("DELETE FROM sessions")
                conn.executemany(
                    "INSERT INTO sessions(payload) VALUES (?)", session_rows
                )
                conn.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
                    (str(version),),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES ('order', ?)",
                    (_encode(normalised_order),),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def close(self) -> None:
        """Close the connection.  Later calls reopen it lazily."""
        self._invalidate()

    # ----------------------------------------------------------------- private
    def _connect(self) -> sqlite3.Connection:
        parent = self._path.parent
        if str(parent):
            parent.mkdir(parents=True, exist_ok=True)
        return sqlite3.connect(
            str(self._path),
            timeout=30.0,
            check_same_thread=False,
            isolation_level=None,  # explicit BEGIN/COMMIT control
        )

    def _open(self) -> sqlite3.Connection:
        """Return the live connection, creating/repairing the DB as needed."""
        if self._conn is not None:
            return self._conn
        conn = self._connect()
        try:
            self._create_schema(conn)
        except sqlite3.DatabaseError:
            # A file exists but is not a usable SQLite database.  There is no
            # data to recover, so remove it (and any stale journal) and retry
            # once with a fresh database so later saves keep working.
            _LOG.warning("Recreating corrupt state database: %s", self._path)
            conn.close()
            self._discard_file()
            conn = self._connect()
            self._create_schema(conn)
        self._conn = conn
        return conn

    def _create_schema(self, conn: sqlite3.Connection) -> None:
        conn.executescript(_SCHEMA_SQL)
        conn.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)",
            (str(CURRENT_SCHEMA_VERSION),),
        )
        conn.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES ('order', '[]')"
        )

    def _version(self, conn: sqlite3.Connection) -> int:
        row = conn.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()
        return _version(row[0] if row else CURRENT_SCHEMA_VERSION)

    @staticmethod
    def _upgrade(conn: sqlite3.Connection, version: int) -> None:
        """Migrate stored data forward to CURRENT_SCHEMA_VERSION in place.

        Version 1 needs no structural changes; the payload fields are already
        normalised by load().  Future versions should add ascending migration
        steps here (each in its own transaction) before updating the marker.
        """
        if version < CURRENT_SCHEMA_VERSION:
            conn.execute(
                "UPDATE meta SET value = ? WHERE key = 'schema_version'",
                (str(CURRENT_SCHEMA_VERSION),),
            )
        elif version > CURRENT_SCHEMA_VERSION:
            _LOG.warning(
                "State schema %s is newer than supported version %s; "
                "reading it without downgrading.",
                version,
                CURRENT_SCHEMA_VERSION,
            )

    def _read_payload(self, conn: sqlite3.Connection) -> dict:
        settings = {}
        for key, value in conn.execute("SELECT key, value FROM settings"):
            settings[str(key)] = _decode(value, None)

        row = conn.execute(
            "SELECT value FROM meta WHERE key = 'order'"
        ).fetchone()
        stored_order = _decode(row[0], []) if row else []
        if not isinstance(stored_order, list):
            stored_order = []

        accounts = []
        for username, payload in conn.execute(
            "SELECT username, payload FROM accounts ORDER BY sort_order, username"
        ):
            data = _decode(payload, {})
            if not isinstance(data, dict):
                data = {}
            data.setdefault("username", username)
            accounts.append(data)

        # Trust the stored order, then append any account missing from it so a
        # partial database can never make an account disappear.
        by_key = {}
        for account in accounts:
            key = str(account.get("username") or "").lower()
            if key:
                by_key.setdefault(key, account)
        ordered = []
        seen = set()
        for name in stored_order:
            name = str(name).lower()
            if name in by_key and name not in seen:
                ordered.append(by_key[name])
                seen.add(name)
        for name, account in by_key.items():
            if name not in seen:
                ordered.append(account)
                seen.add(name)

        stats = {}
        for username, payload in conn.execute("SELECT username, payload FROM stats"):
            data = _decode(payload, {})
            if isinstance(data, dict):
                stats[str(username).lower()] = data

        sessions = []
        for (payload,) in conn.execute("SELECT payload FROM sessions ORDER BY id"):
            data = _decode(payload, None)
            if isinstance(data, dict):
                sessions.append(data)

        return {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "settings": settings,
            "order": [str(a.get("username") or "").lower() for a in ordered],
            "stats": stats,
            "sessions_log": sessions,
            "accounts": ordered,
        }

    def _discard_file(self) -> None:
        """Remove an unusable database and its sidecars (best effort)."""
        paths = [self._path]
        paths.extend(
            Path(str(self._path) + suffix)
            for suffix in ("-journal", "-wal", "-shm")
        )
        for path in paths:
            try:
                path.unlink()
            except OSError:
                pass

    def _invalidate(self) -> None:
        with self._lock:
            conn, self._conn = self._conn, None
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass


if __name__ == "__main__":  # pragma: no cover - tiny manual smoke demo
    demo = StateStorage()
    demo.save({
        "schema_version": CURRENT_SCHEMA_VERSION,
        "settings": {"theme": "dark"},
        "order": ["demo"],
        "stats": {"demo": {"samples": [], "sessions": 0, "seconds": 0.0}},
        "sessions_log": [],
        "accounts": [{"username": "demo", "auto_record": False}],
    })
    print(json.dumps(demo.load(), indent=2, sort_keys=True))
    demo.close()
