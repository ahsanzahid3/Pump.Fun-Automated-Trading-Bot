#!/usr/bin/env python3
"""
core/helius_pool.py — round-robin Helius endpoints with a per-key rate cap.

Helius counts every RPC call against the key in the URL, so a wallet poll loop
can burn a single key in seconds. This pool:

  * accepts bare keys ("abc-123") or full URLs ("https://…?api-key=abc-123"),
  * hands requests to keys in round-robin order,
  * allows each key at most `rps` requests per second (default 5),
  * parks a key that answered 429 for a cooldown, and
  * picks the next healthy endpoint for WebSocket reconnects.
"""

from __future__ import annotations

import re
import threading
import time
from urllib.parse import urlparse

_COOLDOWN_SECONDS = 30.0


def _endpoint(line: str) -> dict | None:
    """Normalise one line of Helius.txt into {id, http, wss}."""
    text = (line or "").strip()
    if not text or text.startswith("#"):
        return None

    if re.match(r"^wss?://", text):
        wss = text
        http = re.sub(r"^wss?://", "https://", text)
    elif re.match(r"^https?://", text):
        http = text
        wss = re.sub(r"^https?://", "wss://", text)
    else:  # bare key
        http = f"https://mainnet.helius-rpc.com/?api-key={text}"
        wss = f"wss://mainnet.helius-rpc.com/?api-key={text}"

    # A short, non-secret label for logs: host + last 4 of the key.
    query = urlparse(http).query
    key = ""
    for part in query.split("&"):
        if part.startswith("api-key="):
            key = part[len("api-key="):]
            break
    ident = f"{urlparse(http).netloc}:{key[-4:]}" if key else urlparse(http).netloc
    return {"id": ident, "http": http, "wss": wss}


class HeliusPool:
    def __init__(self, lines: list[str], rps: float = 5.0):
        endpoints = [e for e in (_endpoint(l) for l in lines) if e]
        self.endpoints = endpoints
        self.rps = max(0.1, float(rps))
        self._cond = threading.Condition()
        self._tokens = [self.rps] * len(endpoints)
        self._cool_until = [0.0] * len(endpoints)
        self._last = time.monotonic()
        self._rr = 0
        self._ws_idx = 0
        self.stats = {"requests": 0, "waits": 0, "cooldowns": 0, "fallbacks": 0}

    # ── internal ────────────────────────────────────────────────────────────
    def _refill(self, now: float) -> None:
        elapsed = now - self._last
        if elapsed <= 0:
            return
        self._last = now
        for i in range(len(self._tokens)):
            if self._tokens[i] < self.rps:
                self._tokens[i] = min(self.rps, self._tokens[i] + elapsed * self.rps)

    def _free_index(self, now: float) -> int | None:
        for offset in range(len(self.endpoints)):
            i = (self._rr + offset) % len(self.endpoints)
            if self._cool_until[i] <= now and self._tokens[i] >= 1.0:
                return i
        return None

    # ── public ──────────────────────────────────────────────────────────────
    def next_http(self, timeout: float = 3.0) -> str | None:
        """A URL with capacity, waiting briefly if every key is saturated."""
        if not self.endpoints:
            return None
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                now = time.monotonic()
                self._refill(now)
                i = self._free_index(now)
                if i is not None:
                    self._tokens[i] -= 1.0
                    self._rr = (i + 1) % len(self.endpoints)
                    self.stats["requests"] += 1
                    return self.endpoints[i]["http"]

                remaining = deadline - now
                if remaining <= 0:
                    # No capacity: use the least-recently cooled endpoint anyway.
                    healthy = [j for j in range(len(self.endpoints)) if self._cool_until[j] <= now]
                    pool = healthy or list(range(len(self.endpoints)))
                    j = pool[self._rr % len(pool)]
                    self._rr = (j + 1) % len(self.endpoints)
                    self.stats["fallbacks"] += 1
                    return self.endpoints[j]["http"]

                self.stats["waits"] += 1
                # Wake when a token should have regenerated.
                self._cond.wait(min(remaining, 1.0 / self.rps))

    def next_ws(self) -> str | None:
        """The next healthy endpoint for a WebSocket connection (no token cost)."""
        if not self.endpoints:
            return None
        with self._cond:
            now = time.monotonic()
            for offset in range(len(self.endpoints)):
                i = (self._ws_idx + offset) % len(self.endpoints)
                if self._cool_until[i] <= now:
                    self._ws_idx = (i + 1) % len(self.endpoints)
                    return self.endpoints[i]["wss"]
            i = self._ws_idx % len(self.endpoints)
            self._ws_idx = (i + 1) % len(self.endpoints)
            return self.endpoints[i]["wss"]

    def current_ws(self) -> str | None:
        if not self.endpoints:
            return None
        return self.endpoints[self._ws_idx % len(self.endpoints)]["wss"]

    def report_429(self, url: str | None = None) -> None:
        """Park the key that just answered 429 and move on."""
        with self._cond:
            now = time.monotonic()
            target = None
            for i, ep in enumerate(self.endpoints):
                if url and url in (ep["http"], ep["wss"]):
                    target = i
                    break
            if target is None:
                target = self._ws_idx % len(self.endpoints)
            self._cool_until[target] = now + _COOLDOWN_SECONDS
            self._tokens[target] = 0.0
            self.stats["cooldowns"] += 1
            self._ws_idx = (target + 1) % len(self.endpoints)

    def status(self) -> dict:
        with self._cond:
            now = time.monotonic()
            self._refill(now)
            return {
                "keys": len(self.endpoints),
                "rps": self.rps,
                "cooling": sum(1 for t in self._cool_until if t > now),
                **self.stats,
            }
