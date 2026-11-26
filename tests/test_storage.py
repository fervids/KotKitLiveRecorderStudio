"""Tests for the embedded SQLite state persistence layer."""
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path

from tests._path import *  # noqa: F401,F403
from gui.webapp import storage as storage_mod
from gui.webapp.storage import (
    CURRENT_SCHEMA_VERSION,
    StateStorage,
    default_payload,
)


def make_payload(tag="base", count=3) -> dict:
    """Build a complete payload shaped like AppState.save() produces."""
    names = [f"user{i}" for i in range(count)]
    return {
        "schema_version": 1,
        "settings": {
            "theme": "dark",
            "poll_interval": 90,
            "auto_record": False,
            "nested": {"gap_ms": [500, 700], "profile": {"name": "chrome"}},
            "tag": tag,
        },
        "order": names,
        "stats": {
            name: {
                "samples": [[1000 + i, 10 + i], [1001 + i, 25 + i]],
                "sessions": i,
                "seconds": i * 12.5,
            }
            for i, name in enumerate(names)
        },
        "sessions_log": [
            {
                "username": names[0],
                "start": 1000.0,
                "end": 1060.0,
                "seconds": 60.0,
                "status": "done",
                "output": f"{tag}.mp4",
            }
        ],
        "accounts": [
            {
                "username": name,
                "auto_record": bool(i % 2),
                "added": 1700000000.0 + i,
                "room_id": f"room-{i}",
                "cookie_profile": i,
                "tags": ["alpha", "beta"],
                "notes": f"note {i}",
                "priority": i,
            }
            for i, name in enumerate(names)
        ],
    }


class StorageTestCase(unittest.TestCase):
    """Shared setup: a temp database and tracked storage instances."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "gui_state.sqlite3"
        self.storages = []

    def tearDown(self):
        for storage in self.storages:
            storage.close()
        self.tmp.cleanup()

    def new_storage(self, path=None) -> StateStorage:
        storage = StateStorage(path or self.path)
        self.storages.append(storage)
        return storage

    @staticmethod
    def set_meta(path: Path, key: str, value) -> None:
        """Change a meta row from an independent connection (with commit)."""
        with closing(sqlite3.connect(str(path))) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                (key, str(value)),
            )
            conn.commit()


class RoundTripTests(StorageTestCase):
    def test_full_payload_round_trip(self):
        payload = make_payload("roundtrip", count=3)
        storage = self.new_storage()
        storage.save(payload)

        loaded = storage.load()
        self.assertEqual(set(loaded), set(storage_mod._KNOWN_KEYS))
        self.assertEqual(loaded, payload)
        self.assertEqual(loaded["schema_version"], CURRENT_SCHEMA_VERSION)
        self.assertEqual(loaded["order"], ["user0", "user1", "user2"])
        self.assertEqual(
            loaded["stats"]["user1"]["samples"], [[1001, 11], [1002, 26]]
        )
        self.assertEqual(
            loaded["sessions_log"][0]["output"], "roundtrip.mp4"
        )
        self.assertEqual(loaded["accounts"][2]["cookie_profile"], 2)
        self.assertEqual(loaded["accounts"][0]["tags"], ["alpha", "beta"])

    def test_partial_settings_round_trip(self):
        payload = make_payload("partial")
        payload["settings"] = {
            "theme": "light",
            "nested": {"enabled": True, "values": [1, 2.5, None]},
            "flag": False,
            "empty": "",
        }
        payload["accounts"] = []
        payload["order"] = []
        payload["stats"] = {}
        payload["sessions_log"] = []
        storage = self.new_storage()
        storage.save(payload)

        loaded = storage.load()
        self.assertEqual(loaded["settings"], payload["settings"])
        for key in payload["settings"]:
            self.assertIn(key, loaded["settings"])
        self.assertEqual(loaded["settings"]["nested"]["values"], [1, 2.5, None])
        self.assertIs(loaded["settings"]["flag"], False)

    def test_unknown_keys_are_ignored(self):
        payload = make_payload()
        payload["mystery"] = {"do-not": "persist"}
        storage = self.new_storage()
        storage.save(payload)
        self.assertNotIn("mystery", storage.load())


class RobustnessTests(StorageTestCase):
    def test_missing_database_yields_safe_defaults(self):
        storage = self.new_storage()
        self.assertEqual(storage.load(), default_payload())
        self.assertEqual(storage.load()["schema_version"], 1)

    def test_corrupt_database_yields_safe_defaults_and_recovers(self):
        self.path.write_bytes(b"this is not a sqlite database at all")
        storage = self.new_storage()
        self.assertEqual(storage.load(), default_payload())

        # A later save must still work after the corrupt file was discarded.
        payload = make_payload("after-corruption")
        storage.save(payload)
        self.assertEqual(storage.load(), payload)

    def test_partial_database_yields_safe_defaults(self):
        # Only one of the expected tables exists.
        with closing(sqlite3.connect(str(self.path))) as conn:
            conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
            conn.commit()
        storage = self.new_storage()
        self.assertEqual(storage.load(), default_payload())

    def test_older_schema_version_is_upgraded_in_place(self):
        storage = self.new_storage()
        payload = make_payload("old")
        storage.save(payload)
        self.set_meta(self.path, "schema_version", 0)

        self.assertEqual(storage.load(), payload)
        with closing(sqlite3.connect(str(self.path))) as conn:
            version = conn.execute(
                "SELECT value FROM meta WHERE key = 'schema_version'"
            ).fetchone()[0]
        self.assertEqual(version, str(CURRENT_SCHEMA_VERSION))

    def test_unreadable_version_is_normalised(self):
        storage = self.new_storage()
        storage.save(make_payload("weird"))
        self.set_meta(self.path, "schema_version", "not-a-number")
        self.assertEqual(storage.load()["schema_version"], CURRENT_SCHEMA_VERSION)

    def test_newer_schema_version_is_not_downgraded(self):
        storage = self.new_storage()
        payload = make_payload("future")
        storage.save(payload)
        self.set_meta(self.path, "schema_version", 99)

        self.assertEqual(storage.load(), payload)
        storage.save(payload)
        with closing(sqlite3.connect(str(self.path))) as conn:
            version = conn.execute(
                "SELECT value FROM meta WHERE key = 'schema_version'"
            ).fetchone()[0]
        self.assertEqual(version, "99")


class ConcurrencyTests(StorageTestCase):
    def test_concurrent_saves_are_consistent(self):
        storage = self.new_storage()
        payloads = [make_payload(f"thread-{i}") for i in range(8)]
        barrier = threading.Barrier(len(payloads))
        errors = []

        def worker(payload):
            try:
                barrier.wait()
                for _ in range(12):
                    storage.save(payload)
            except Exception as exc:  # pragma: no cover - surfaced below
                errors.append(exc)

        threads = [
            threading.Thread(target=worker, args=(payload,))
            for payload in payloads
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(errors, [])
        loaded = storage.load()
        self.assertIn(loaded, payloads)
        # The database itself must still be structurally sound.
        with closing(sqlite3.connect(str(self.path))) as conn:
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_concurrent_instances_do_not_corrupt_each_other(self):
        first = self.new_storage()
        second = self.new_storage()
        payloads = [make_payload(f"instance-{i}") for i in range(4)]
        barrier = threading.Barrier(len(payloads))
        errors = []

        def worker(storage, payload):
            try:
                barrier.wait()
                for _ in range(8):
                    storage.save(payload)
                    storage.load()
            except Exception as exc:  # pragma: no cover - surfaced below
                errors.append(exc)

        threads = [
            threading.Thread(target=worker, args=(first if i % 2 else second, payload))
            for i, payload in enumerate(payloads)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(errors, [])
        self.assertIn(first.load(), payloads)


class ReopenTests(StorageTestCase):
    def test_new_instance_sees_saved_data(self):
        payload = make_payload("reopen")
        first = self.new_storage()
        first.save(payload)
        first.close()

        second = self.new_storage()
        self.assertEqual(second.load(), payload)

    def test_close_then_reuse_same_instance(self):
        payload = make_payload("reuse")
        storage = self.new_storage()
        storage.save(payload)
        storage.close()
        self.assertEqual(storage.load(), payload)


if __name__ == "__main__":
    unittest.main()
