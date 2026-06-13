#!/usr/bin/env python3
"""
streams/base_stream.py — Abstract Base Class for Resilient WebSocket Clients

Provides generalized retry backoff curves, socket lifetime tracking, and
auto-reconnection loops. All concrete stream handlers inherit from this.
"""

import asyncio
import time
import traceback
from abc import ABC, abstractmethod
from typing import Optional


class BaseStream(ABC):
    """
    Abstract base for WebSocket stream consumers.

    Subclasses must implement:
      - ws_uri()       -> return the WebSocket URI to connect to
      - handle_message(raw: str) -> process one incoming message
      - on_connected() -> called once after successful connection (send subscriptions)

    Features:
      - Exponential backoff on reconnect (2s, 4s, 8s, ... max 60s)
      - Socket lifetime tracking
      - Graceful shutdown via stop_event
    """

    def __init__(self, name: str):
        self.name = name
        self._reconnect_delay = 2.0
        self._max_reconnect_delay = 60.0
        self._stop_requested = False
        self._connected_since: Optional[float] = None
        self._total_messages = 0

    @property
    @abstractmethod
    def ws_uri(self) -> str:
        ...

    @abstractmethod
    async def handle_message(self, raw: str):
        ...

    @abstractmethod
    async def on_connected(self, ws):
        ...

    @abstractmethod
    async def on_rate_limited(self):
        """Called when a 429/rate-limit is detected."""
        ...

    @property
    def is_connected(self) -> bool:
        return self._connected_since is not None

    @property
    def uptime(self) -> float:
        if self._connected_since is None:
            return 0.0
        return time.time() - self._connected_since

    @property
    def message_count(self) -> int:
        return self._total_messages

    def request_stop(self):
        self._stop_requested = True

    async def run(self):
        """
        Main run loop: connect, subscribe, handle messages,
        reconnect on disconnect with backoff.
        """
        while not self._stop_requested:
            try:
                import websockets
            except ImportError:
                print(f"  [{self.name}] 'websockets' package not found. Install: pip install websockets")
                return

            try:
                print(f"  [{self.name}] Connecting to {self.ws_uri[:50]}…", flush=True)
                async with websockets.connect(
                    self.ws_uri,
                    ping_interval=20,
                    ping_timeout=10,
                ) as ws:
                    self._connected_since = time.time()
                    self._reconnect_delay = 2.0  # reset on successful connect
                    await self.on_connected(ws)

                    async for raw in ws:
                        self._total_messages += 1
                        try:
                            await self.handle_message(raw)
                        except Exception as e:
                            print(f"  [{self.name}] Message handler error: {e}", flush=True)
                            traceback.print_exc()

            except asyncio.CancelledError:
                break
            except Exception as exc:
                self._connected_since = None
                exc_str = str(exc)
                print(f"  [{self.name}] Disconnected ({exc_str})", flush=True)

                # Check for rate limiting
                if "429" in exc_str or "rate limit" in exc_str.lower():
                    try:
                        await self.on_rate_limited()
                    except Exception:
                        pass

                if self._stop_requested:
                    break

                print(
                    f"  [{self.name}] Reconnecting in {self._reconnect_delay:.0f}s...",
                    flush=True,
                )
                await asyncio.sleep(self._reconnect_delay)
                self._reconnect_delay = min(
                    self._reconnect_delay * 2,
                    self._max_reconnect_delay,
                )

        print(f"  [{self.name}] Stopped.", flush=True)
