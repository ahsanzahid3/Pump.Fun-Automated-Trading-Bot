#!/usr/bin/env python3
"""
storage/json_manager.py -- State Persistence Engines

Provides robust loading and state flushing methods that use atomic write loops
(writing data first to a temporary file, then overwriting the target file) to
prevent data corruption during unexpected application closures.
"""

import os
import json
import tempfile
import threading
from config import SEEN_SOCIALS_PATH


class JsonManager:
    """Thread-safe JSON file persistence with atomic writes."""

    def __init__(self):
        self._socials_lock = threading.Lock()

    # -- Seen Socials --
    def save_seen_socials(self, websites: set, twitters: set):
        """Atomically write seen social URLs to disk."""
        data = {
            "websites": sorted(websites),
            "twitters": sorted(twitters),
        }
        self._atomic_write(SEEN_SOCIALS_PATH, data)

    def load_seen_socials(self):
        """Load previously-seen social URLs from disk."""
        if not os.path.exists(SEEN_SOCIALS_PATH):
            return set(), set()
        try:
            with open(SEEN_SOCIALS_PATH) as f:
                data = json.load(f)
            websites = set(data.get("websites", []))
            twitters = set(data.get("twitters", []))
            return websites, twitters
        except (json.JSONDecodeError, IOError):
            return set(), set()

    # -- Atomic Write Helper --
    @staticmethod
    def _atomic_write(path: str, data):
        """Write JSON to a temp file, then atomically rename over target."""
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(
            suffix=".tmp",
            prefix=os.path.basename(path) + ".",
            dir=os.path.dirname(path) or ".",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            os.replace(tmp_path, path)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

    @staticmethod
    def load_json(path: str, default=None):
        """Safely load a JSON file, returning default on failure."""
        if not os.path.exists(path):
            return default
        try:
            with open(path, "r") as f:
                return json.load(f)
        except (json.JSONDecodeError, IOError):
            return default

    @staticmethod
    def save_json(path: str, data):
        """Atomically save a JSON file."""
        JsonManager._atomic_write(path, data)
