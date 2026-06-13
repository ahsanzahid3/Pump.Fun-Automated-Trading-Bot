#!/usr/bin/env python3
"""
core/logger.py — Custom Stream Interceptor

Captures stdout/stderr for UI retrieval via the web server's /api/backend-logs
endpoint. Thread-safe bounded deque with sequential IDs.
"""

import sys
import threading
import collections
from datetime import datetime


class LogBuffer:
    """Thread-safe bounded log buffer with sequential IDs."""

    def __init__(self, maxlen: int = 200):
        self.logs = collections.deque(maxlen=maxlen)
        self.lock = threading.Lock()
        self.counter = 0

    def append(self, level: str, message: str):
        with self.lock:
            self.counter += 1
            self.logs.append({
                "id": self.counter,
                "timestamp": datetime.now().strftime("%H:%M:%S"),
                "level": level,
                "message": message,
            })

    def get_since(self, since_id: int = 0):
        """Return all logs with id > since_id."""
        with self.lock:
            return [log for log in self.logs if log["id"] > since_id]

    def get_all(self):
        with self.lock:
            return list(self.logs)


class LogStreamInterceptor:
    """Replaces sys.stdout/sys.stderr. Writes to original stream AND LogBuffer."""

    def __init__(self, original_stream, level: str, buffer: LogBuffer):
        self.original_stream = original_stream
        self.level = level
        self.buffer = buffer
        self._line_buffer = ""

    def write(self, message):
        if hasattr(self.original_stream, "write"):
            self.original_stream.write(message)
        if hasattr(self.original_stream, "flush"):
            self.original_stream.flush()

        self._line_buffer += message
        if "\n" in self._line_buffer:
            lines = self._line_buffer.split("\n")
            for line in lines[:-1]:
                stripped = line.strip()
                if stripped and not all(c in "═─ \t\r\n" for c in stripped):
                    self.buffer.append(self.level, stripped)
            self._line_buffer = lines[-1]

    def flush(self):
        if hasattr(self.original_stream, "flush"):
            self.original_stream.flush()


# ── Global singleton ─────────────────────────────────────────────────────────
log_buffer = LogBuffer()


def install():
    """Replace sys.stdout/sys.stderr with interceptors."""
    sys.stdout = LogStreamInterceptor(sys.stdout, "info", log_buffer)
    sys.stderr = LogStreamInterceptor(sys.stderr, "error", log_buffer)
