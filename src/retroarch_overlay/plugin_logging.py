"""Per-plugin log files.

Plugins are imported under synthetic package names (``_retroarch_overlay_plugin_<id>_<hash>``),
which sit outside the ``retroarch_overlay`` logger the host writes to disk, so a plugin's
``logging.getLogger(__name__)`` records would otherwise go nowhere. The plugin loader calls
:func:`configure_plugin_log` for each plugin's package logger before importing it: every record
goes to ``<plugin state directory>/<slug>.log`` at DEBUG, and INFO and above (DEBUG too with the
Plugin Manager's diagnostics option) also reach the host's ``retroarch-overlay.log``.

A plugin that wants fixed logger names (to be importable outside the loader, as in its own
tests) can call :func:`configure_plugin_log` for its own root name too.
"""

from __future__ import annotations

import logging
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

HOST_LOGGER = "retroarch_overlay"
LOG_BYTES, LOG_BACKUPS = 1024 * 1024, 3
_FORMAT = "%(asctime)s %(levelname)s thread=%(threadName)s %(name)s: %(message)s"


class _ForwardToHost(logging.Handler):
    """Hand records to the host logger's handlers; the plugin logger does not propagate there."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)

    def emit(self, record: logging.LogRecord) -> None:
        for handler in logging.getLogger(HOST_LOGGER).handlers:
            if record.levelno >= handler.level:
                handler.handle(record)


def configure_plugin_log(logger_name: str, state_directory: Path | None, file_name: str,
                         diagnostics: bool = False) -> Path | None:
    """Idempotently give logger_name a DEBUG file in state_directory; returns its path.

    The file is opened on the first record, so a plugin that never logs leaves no empty file.
    """
    logger = logging.getLogger(logger_name)
    logger.setLevel(logging.DEBUG)
    if logger_name == HOST_LOGGER or logger_name.startswith(HOST_LOGGER + "."):
        logger.propagate = False  # the forwarder decides what reaches the host file
    forward = next((handler for handler in logger.handlers if isinstance(handler, _ForwardToHost)), None)
    if forward is None:
        forward = _ForwardToHost()
        logger.addHandler(forward)
    forward.setLevel(logging.DEBUG if diagnostics else logging.INFO)
    if state_directory is None:
        return None
    path = (Path(state_directory).expanduser() / file_name).resolve()
    for handler in logger.handlers:
        if isinstance(handler, RotatingFileHandler) and Path(handler.baseFilename) == path:
            return path
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(path, maxBytes=LOG_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8",
                                      delay=True)
    except OSError as error:
        logger.warning("Plugin log file unavailable at %s: %s", path, error)
        return None
    handler.setLevel(logging.DEBUG)
    handler.setFormatter(logging.Formatter(_FORMAT))
    logger.addHandler(handler)
    return path


class ChangeLog:
    """Log a keyed value only when it changes, so per-poll code paths do not flood the file."""

    def __init__(self, logger: logging.Logger) -> None:
        self._logger = logger
        self._last: dict[str, object] = {}
        self._lock = threading.Lock()

    def changed(self, key: str, value: object, level: int, message: str, *args: object) -> bool:
        with self._lock:
            if key in self._last and self._last[key] == value:
                return False
            self._last[key] = value
        self._logger.log(level, message, *args)
        return True

    def forget(self, key: str | None = None) -> None:
        with self._lock:
            if key is None:
                self._last.clear()
            else:
                self._last.pop(key, None)
