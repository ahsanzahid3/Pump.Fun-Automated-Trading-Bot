"""
dotenv.py — Lightweight .env loader (zero external dependencies)

Reads `.env` from BASE_DIR, parses key=value lines, and stuffs them into
os.environ using a `PF_` prefix (so `PORT` becomes `PF_PORT`) to avoid
collisions with existing OS environment variables.

Call `load_dotenv(base_dir)` once at import time, then all consumers read
via `os.environ.get("PF_PORT", default)` — no `python-dotenv` required.
"""

import os
import re


# Prefix used to namespace all .env vars and avoid OS env conflicts.
_PREFIX = "PF_"


def load_dotenv(base_dir: str) -> dict:
    """
    Parse .env from base_dir and set PF_-prefixed env vars.
    Returns a plain dict of the raw (unprefixed) key→value pairs.
    """
    path = os.path.join(base_dir, ".env")
    if not os.path.isfile(path):
        raise FileNotFoundError(f".env not found at {path}")

    raw: dict[str, str] = {}
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            # skip blanks / comments
            if not line or line.startswith("#"):
                continue
            # split on first =
            m = re.match(r"^(?P<key>[A-Za-z_][A-Za-z_0-9]*?)=(?P<val>.*)$", line)
            if not m:
                continue
            key = m.group("key")
            val = m.group("val").strip()
            # Strip optional surrounding quotes
            if len(val) >= 2 and val[0] in ('"', "'") and val[-1] == val[0]:
                val = val[1:-1]
            raw[key] = val

    # Write into os.environ with prefix
    for k, v in raw.items():
        os.environ[f"{_PREFIX}{k}"] = v

    return raw


def env(key: str, default: str | None = None) -> str | None:
    """
    Read a PF_-prefixed env var.  Unlike os.environ.get, this won't
    accidentally pick up a system-level env var with the same name.
    """
    return os.environ.get(f"{_PREFIX}{key}", default)


def env_int(key: str, default: int = 0) -> int:
    v = env(key)
    if v is None:
        return default
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def env_float(key: str, default: float = 0.0) -> float:
    v = env(key)
    if v is None:
        return default
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def env_list(key: str, separator: str = ",", default: list | None = None) -> list[str]:
    v = env(key)
    if not v:
        return default or []
    return [item.strip() for item in v.split(separator) if item.strip()]


def env_bool(key: str, default: bool = False) -> bool:
    v = env(key)
    if v is None:
        return default
    return v.lower() in ("1", "true", "yes", "on")
