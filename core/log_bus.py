from __future__ import annotations

import logging
import sys
import threading
from collections import deque


class RingBufferLogHandler(logging.Handler):
    """Thread-safe in-memory log ring buffer for NiceGUI Settings & Logs tab."""

    def __init__(self, max_lines: int = 500) -> None:
        super().__init__()
        self._lines: deque[str] = deque(maxlen=max_lines)
        self._lock = threading.Lock()
        self.setFormatter(
            logging.Formatter(
                fmt="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
        )

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            with self._lock:
                self._lines.append(msg)
        except Exception:
            self.handleError(record)

    def get_lines(self, limit: int | None = None) -> list[str]:
        with self._lock:
            items = list(self._lines)
        if limit is not None and limit > 0:
            return items[-limit:]
        return items

    def clear(self) -> None:
        with self._lock:
            self._lines.clear()


GLOBAL_LOG_BUFFER = RingBufferLogHandler(max_lines=600)


def setup_logging(level: int = logging.INFO) -> RingBufferLogHandler:
    root = logging.getLogger("muse_studio")
    root.setLevel(level)
    if GLOBAL_LOG_BUFFER not in root.handlers:
        root.addHandler(GLOBAL_LOG_BUFFER)
    if sys.stderr is not None and not any(isinstance(h, logging.StreamHandler) for h in root.handlers):
        console = logging.StreamHandler(sys.stderr)
        console.setFormatter(GLOBAL_LOG_BUFFER.formatter)
        root.addHandler(console)
    return GLOBAL_LOG_BUFFER
