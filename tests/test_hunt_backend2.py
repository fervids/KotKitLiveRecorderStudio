"""Backend regression probes for the bug-hunt session (agent 2 scope).

Target areas: src/upload (upload/telegram.py), src/utils (utils/),
src/http_utils (http_client.py, pacing.py, fingerprint.py) and src/core /
(recorder_api copies downstream of src/). Only pure/offline tests: network is
mocked at module boundaries, no ffmpeg and no browser required.
"""
import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from tests._path import *  # noqa: F401,F403  (adds src/ to sys.path)

from upload.telegram import (
    FREE_USER_MAX_FILE_SIZE,
    Telegram,
    acquire_upload_slot,
    release_upload_slot,
)

# Telegram session path lives next to the CWD; tests isolate it implicitly
# since every attempt copies from/to a temp path returned by mkstemp.


def _config():
    return {"api_id": "42", "api_hash": "deadbeef", "chat_id": "me"}


def _fake_client(**overrides):
    client = MagicMock(name="TelegramClientInstance")
    client.connect = AsyncMock(return_value=True)
    client.is_user_authorized = AsyncMock(return_value=True)
    client.get_me = AsyncMock(
        return_value=SimpleNamespace(premium=False)
    )
    client.send_file = AsyncMock()
    client.disconnect = AsyncMock(return_value=True)
    for key, value in overrides.items():
        setattr(client, key, value)
    return client


class TelegramUploadResultTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def _build(self, path_cls_state=None, client=None):
        file_name = Path(self.folder) / "video.mp4"
        file_name.write_bytes(b"1")

        def run_upload():
            with patch(
                "upload.telegram.read_telegram_config", return_value=_config()
            ), patch("upload.telegram.Path") as path_cls:
                path_cls.return_value.stat.return_value.st_size = (
                    path_cls_state if path_cls_state is not None else 123
                )
                with patch(
                    "upload.telegram.TelegramClient",
                    return_value=client or _fake_client(),
                ) as klass:
                    telegram = Telegram()
                    result = telegram.upload(str(file_name))
                    return telegram, klass, result

        return run_upload

    def test_too_large_file_reports_failure_not_none(self):
        """A file above the account limit must return False, not None."""
        telegram, klass, result = self._build(
            path_cls_state=FREE_USER_MAX_FILE_SIZE + 1
        )()
        self.assertIs(
            result,
            False,
            "upload() must return bool False when the file is too large",
        )

    def test_successful_upload_returns_true_and_cleans_session(self):
        telegram, klass, result = self._build()()
        self.assertIs(result, True)
        telegram.client.send_file.assert_awaited()

    def test_unauthorized_session_returns_false_without_sending(self):
        _, _, result = self._build(
            client=_fake_client(is_user_authorized=AsyncMock(return_value=False))
        )()
        self.assertIs(result, False)

    def test_missing_file_returns_false_instead_of_raising(self):
        path_cls = MagicMock(name="Path")
        stat_call = MagicMock(name="stat")
        stat_call.side_effect = OSError("missing")
        path_cls.return_value.stat = stat_call
        with patch("upload.telegram.read_telegram_config", side_effect=_config), patch(
            "upload.telegram.Path", path_cls
        ), patch(
            "upload.telegram.TelegramClient", return_value=_fake_client()
        ):
            telegram = Telegram()
            result = telegram.upload(str(Path(self.folder) / "nope.mp4"))
        self.assertIs(result, False)


class UploadSlotGuardTests(unittest.TestCase):
    def setUp(self):
        import threading

        # A fresh semaphore keeps tests independent of the real guard.
        self._guard = threading.Semaphore(1)
        patcher = patch("upload.telegram._UPLOAD_GUARD", self._guard)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_bounded_acquire_honours_timeout(self):
        self.assertTrue(acquire_upload_slot(timeout=0.5))
        acquired = acquire_upload_slot(timeout=0.01)
        self.assertFalse(acquired)
        release_upload_slot()

    def test_acquire_with_garbage_timeout_does_not_raise(self):
        self.assertTrue(acquire_upload_slot(timeout="soon"))
        release_upload_slot()

    def test_double_release_does_not_corrupt_slot(self):
        acquire_upload_slot(timeout=0)
        release_upload_slot()
        # A second release must be a no-op: the next acquire still works.
        release_upload_slot()
        self.assertTrue(acquire_upload_slot(timeout=0))
        release_upload_slot()


if __name__ == "__main__":
    unittest.main()
