#!/usr/bin/env python3
"""
services/price_broadcaster.py — Asynchronous WebSocket Broadcast Server

Runs alongside the PumpDevStream in the main event loop. Accepts browser
WebSocket connections and broadcasts price updates in real time so the
front-end never needs to poll for prices.

Thread-safety: all clients run on the same event loop as PumpDevStream,
so no locks are needed for the client set.
"""

import asyncio
import json


class PriceBroadcaster:
    """
    Lightweight WS server: one endpoint (/ws) that sends price updates
    to all connected browser clients on every PumpDev price tick.
    """

    def __init__(self, host="127.0.0.1", port=8081):
        self.host = host
        self.port = port
        self._clients = set()
        self._server = None

    # ── Public API (called from PumpDevStream, same event loop) ──────────────

    def broadcast(self, mint: str, mc_usd: float):
        """Fire-and-forget: schedule a broadcast without blocking the caller."""
        if not self._clients:
            return
        message = json.dumps({
            "type": "price_update",
            "mint": mint,
            "usd_market_cap": round(mc_usd, 2),
        })
        asyncio.create_task(self._send_all(message))

    # ── Internal ─────────────────────────────────────────────────────────────

    async def _send_all(self, message: str):
        """Send to every connected client; drop dead connections."""
        if not self._clients:
            return
        dead = set()
        for ws in list(self._clients):
            try:
                await ws.send(message)
            except Exception:
                dead.add(ws)
        if dead:
            self._clients -= dead

    async def _handler(self, websocket):
        """Per-client handler — we only send, never receive."""
        self._clients.add(websocket)
        addr = websocket.remote_address
        print(f"  [BROADCASTER] Browser connected ({addr[0]}:{addr[1]}) — "
              f"{len(self._clients)} client(s)", flush=True)
        try:
            # Keep the connection open by consuming incoming frames (ping/pong)
            async for _ in websocket:
                pass
        except Exception:
            pass
        finally:
            self._clients.discard(websocket)
            print(f"  [BROADCASTER] Browser disconnected ({addr[0]}:{addr[1]}) — "
                  f"{len(self._clients)} client(s)", flush=True)

    async def run(self):
        """Start the WS server and run forever."""
        try:
            import websockets
        except ImportError:
            print("  [BROADCASTER] 'websockets' not installed — install with "
                  "'pip install websockets'", flush=True)
            return

        print(f"  [BROADCASTER] Starting on ws://{self.host}:{self.port}/ws",
              flush=True)
        async with websockets.serve(self._handler, self.host, self.port):
            await asyncio.Future()  # run forever
