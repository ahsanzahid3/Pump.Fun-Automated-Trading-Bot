#!/usr/bin/env python3
"""
streams/pumpdev_stream.py — Sub-100ms High-Frequency Price Ingest Feed

Connects to pumpfun.dulyhired.com for real-time price updates (subscribeTokenTrade).
Strictly parses payload frames and updates values inside StateEngine,
keeping the feed entirely decoupled from execution choices.
"""

import json
import asyncio
import time

from streams.base_stream import BaseStream
from config import PUMPDEV_WS_URI
from core.state import StateEngine
from core.candles import candles


class PumpDevStream(BaseStream):
    """
    Low-latency price feed from pumpfun.dulyhired.com.

    On create events: initializes price cache entry.
    On trade events: updates price cache entry only.

    Dynamic token subscriptions are managed via a subscription queue
    consumed from state.mints_to_subscribe.
    """

    def __init__(self, state: StateEngine, broadcaster=None):
        super().__init__("PUMPDEV")
        self.state = state
        self.broadcaster = broadcaster
        self._subscribed_mints = set()
        self._ws = None
        self._seen_events: dict[str, float] = {}
        self._known_mints: set[str] = set()

    def _accept(self, data: dict) -> bool:
        """Terminal-side filter: SOL pairs only, real pump mints, no duplicates."""
        mint = str(data.get("mint") or "")
        if len(mint) < 32 or not mint.endswith("pump"):
            return False
        if data.get("isSolQuote") is False:
            return False

        sig = data.get("signature") or ""
        if sig:
            key = f"{sig}:{mint}:{data.get('txType') or ''}"
            now = time.time()
            if key in self._seen_events:
                return False          # same fill delivered twice
            self._seen_events[key] = now
            if len(self._seen_events) > 5000:
                cutoff = now - 60
                for k, t in list(self._seen_events.items()):
                    if t < cutoff:
                        del self._seen_events[k]
        return True

    @property
    def ws_uri(self) -> str:
        return PUMPDEV_WS_URI

    async def on_connected(self, ws):
        self._ws = ws
        await ws.send(json.dumps({"method": "subscribeNewToken"}))
        print(f"  [PUMPDEV] Connected — listening for real-time prices.", flush=True)

        # Re-subscribe to watchlist + open positions on reconnect
        self._subscribed_mints.clear()
        resub = set()
        for mint in self.state.get_watchlist():
            resub.add(mint)
        for mint in self.state.get_position_mints():
            resub.add(mint)
        if resub:
            await ws.send(json.dumps({
                "method": "subscribeTokenTrade",
                "keys": list(resub),
            }))
            self._subscribed_mints.update(resub)
            print(f"  [PUMPDEV] Re-subscribed to {len(resub)} watched/positioned token(s).", flush=True)

        # Start dynamic subscription handler
        asyncio.create_task(self._handle_dynamic_subscriptions())

    async def on_rate_limited(self):
        """Called when a 429 is detected — reconnect with backoff."""
        print(f"  [PUMPDEV] Rate limited — backing off.", flush=True)

    async def handle_message(self, raw: str):
        data = json.loads(raw)

        # Terminal-side filtering happens here, not on the server.
        if not self._accept(data):
            return

        tx_type = data.get("txType")
        mint = data.get("mint")

        if not mint:
            return

        if tx_type == "create":
            self._known_mints.add(mint)
        elif tx_type in ("buy", "sell") and mint not in self._known_mints:
            # A trade for a token this terminal never saw created: ignore it.
            if not self.state.get_position(mint) and not self.state.get_watchlist_entry(mint):
                return

        sol_price = self.state.get_sol_price()

        if tx_type == "create":
            initial_mc_sol = data.get("marketCapSol")
            if initial_mc_sol is not None:
                mc_usd = initial_mc_sol * sol_price
            else:
                v_sol_raw = data.get("virtualSolReserves", 30_000_000_000)
                v_tokens_raw = data.get("virtualTokenReserves", 1_073_000_000_000_000)
                v_sol = v_sol_raw / 1_000_000_000
                v_tokens = v_tokens_raw / 1_000_000
                mc_usd = ((v_sol / v_tokens) * 1_000_000_000) * sol_price

            self.state.update_price(mint, mc_usd)
            candles.add_trade(mint, mc_usd)
            if self.broadcaster:
                self.broadcaster.broadcast(mint, mc_usd)

            # Auto-subscribe to trades
            if mint not in self._subscribed_mints and self._ws:
                self._subscribed_mints.add(mint)
                await self._ws.send(json.dumps({
                    "method": "subscribeTokenTrade",
                    "keys": [mint],
                }))
        else:
            # Trade event: update price cache only
            live_mc_sol = data.get("marketCapSol")
            if live_mc_sol is not None:
                mc_usd = live_mc_sol * sol_price
            else:
                v_sol_raw = data.get("virtualSolReserves", 0)
                v_tokens_raw = data.get("virtualTokenReserves", 0)
                if v_tokens_raw > 0:
                    v_sol = v_sol_raw / 1_000_000_000
                    v_tokens = v_tokens_raw / 1_000_000
                    mc_usd = ((v_sol / v_tokens) * 1_000_000_000) * sol_price
                else:
                    return

            self.state.update_price(mint, mc_usd)
            try:
                candles.add_trade(mint, mc_usd, float(data.get("solAmount") or 0))
            except (TypeError, ValueError):
                candles.add_trade(mint, mc_usd)
            if self.broadcaster:
                self.broadcaster.broadcast(mint, mc_usd)

    async def _handle_dynamic_subscriptions(self):
        """Periodically check for new mints to subscribe from HTTP proxy."""
        while True:
            await asyncio.sleep(0.1)
            to_sub = self.state.pop_mints_to_subscribe()
            to_sub = [m for m in to_sub if m not in self._subscribed_mints]
            if to_sub and self._ws:
                self._subscribed_mints.update(to_sub)
                try:
                    await self._ws.send(json.dumps({
                        "method": "subscribeTokenTrade",
                        "keys": to_sub,
                    }))
                except Exception:
                    # Re-queue on failure
                    for m in to_sub:
                        self._subscribed_mints.discard(m)
                        self.state.add_mint_to_subscribe(m)
