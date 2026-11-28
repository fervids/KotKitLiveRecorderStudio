"""Logging setup for the recorder.

Two console handlers (INFO to stdout, WARNING+ to stderr) plus an optional
rotating file handler. The file handler is deliberately defensive:

* the file name contains the process id, so two app instances (or a test run
  next to a live app) never contend for the same Windows file handle;
* rollover failures are swallowed with a best-effort unique-name rename, so
  logging never prints ``--- Logging error ---`` tracebacks to stderr;
* an unwritable log directory degrades to stream-only logging instead of
  preventing the application from importing;
* ``TIKTOK_RECORDER_LOG_FILE=0`` disables file logging entirely (useful in CI).
"""
import logging
import os
import sys
import tempfile
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

_LOG_FILE_ENV = "TIKTOK_RECORDER_LOG_FILE"
_LOG_DIR_ENV = "TIKTOK_RECORDER_LOG_DIR"
_DATA_DIR_ENV = "TIKTOK_RECORDER_DATA_DIR"  # shared with gui.webapp.paths
_LOG_DIR_NAME = "TikTokLiveRecorder"
_MAX_BYTES = 5 * 1024 * 1024
_BACKUP_COUNT = 3


def _file_logging_enabled() -> bool:
    """Return False when file logging is explicitly switched off."""
    return os.environ.get(_LOG_FILE_ENV, "1").strip().lower() not in {
        "0", "false", "no", "off", "",
    }


def _log_dir() -> Path | None:
    """Return a writable log folder, or None when file logging is impossible."""
    override = os.environ.get(_LOG_DIR_ENV) or os.environ.get(_DATA_DIR_ENV)
    if override:
        folder = Path(override)
    else:
        base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
        folder = Path(base) / _LOG_DIR_NAME
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    return folder


def _log_path() -> Path:
    """Per-process log path; keeps concurrent instances from sharing a file."""
    folder = _log_dir()
    if folder is None:
        raise OSError("log directory is not writable")
    return folder / f"tiktok-recorder-{os.getpid()}.log"


class SafeRotatingFileHandler(RotatingFileHandler):
    """Rotating handler that never raises from ``doRollover`` on Windows.

    ``os.rename`` fails with WinError 32 when another process holds the log
    open. The stdlib handler turns that into a ``--- Logging error ---``
    traceback for every record. Move the file aside under a unique name
    instead; if that also fails, keep appending to the existing file.
    """

    def doRollover(self) -> None:
        try:
            super().doRollover()
            return
        except OSError:
            pass
        try:
            fallback = f"{self.baseFilename}.{time.time_ns()}.{os.getpid()}.log"
            os.replace(self.baseFilename, fallback)
        except OSError:
            pass
        try:
            if self.stream is not None:
                self.stream.close()
            self.stream = self._open()
        except OSError:
            # StreamHandler.emit reopens the stream on the next record.
            self.stream = None


def _make_file_handler() -> logging.Handler | None:
    """Build the file handler, or None when file logging is unavailable."""
    if not _file_logging_enabled():
        return None
    try:
        handler = SafeRotatingFileHandler(
            _log_path(),
            maxBytes=_MAX_BYTES,
            backupCount=_BACKUP_COUNT,
            encoding="utf-8",
        )
    except Exception:
        # Logging must never prevent the app from starting.
        return None
    handler.setLevel(logging.DEBUG)
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S"
        )
    )
    return handler


class MaxLevelFilter(logging.Filter):
    """
    Filter that only allows log records up to a specified maximum level.
    """

    def __init__(self, max_level):
        super().__init__()
        self.max_level = max_level

    def filter(self, record):
        return record.levelno <= self.max_level


class LoggerManager:
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(LoggerManager, cls).__new__(cls)
            cls._instance.logger = None
            cls._instance.setup_logger()
        return cls._instance

    def setup_logger(self):
        if self.logger is None:
            self.logger = logging.getLogger("logger")
            self.logger.setLevel(logging.DEBUG)
            # A dependency configuring the root logger must not duplicate our
            # records on the console.
            self.logger.propagate = False

            fmt_datefmt = "%Y-%m-%d %H:%M:%S"

            # 1) Console INFO handler (stdout)
            info_handler = logging.StreamHandler(sys.stdout)
            info_handler.setLevel(logging.INFO)
            info_handler.setFormatter(
                logging.Formatter("[*] %(asctime)s - %(message)s", fmt_datefmt)
            )
            info_handler.addFilter(MaxLevelFilter(logging.INFO))
            self.logger.addHandler(info_handler)

            # 2) Console WARNING+ handler (stderr). WARNING used to fall in the
            #    gap between the INFO-only stdout filter and this handler, so
            #    warnings were silently dropped from the console entirely.
            error_handler = logging.StreamHandler()
            error_handler.setLevel(logging.WARNING)
            error_handler.setFormatter(
                logging.Formatter("[!] %(asctime)s - %(message)s", fmt_datefmt)
            )
            self.logger.addHandler(error_handler)

            # 3) Optional file handler — DEBUG level, includes full stack
            #    traces. Rotates at 5 MB, keeps 3 backups. Failure to create it
            #    (locked directory, disabled via env) simply omits it.
            file_handler = _make_file_handler()
            if file_handler is not None:
                self.logger.addHandler(file_handler)


logger = LoggerManager().logger
