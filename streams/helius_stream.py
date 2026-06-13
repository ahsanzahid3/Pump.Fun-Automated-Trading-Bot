#!/usr/bin/env python3
"""
streams/helius_stream.py — On-Chain Wallet Transaction Confirmation Feed

Subscribes to wallet account changes via Helius WebSocket (accountSubscribe).
On each notification, resolves any registered pending TXs via getSignatureStatuses.

Replaces the old HTTP-polling approach with push-based notifications.
"""

import json
import time
import asyncio
import traceback

from streams.base_stream import BaseStream
from core.state import StateEngine
from config import HELIUS_WSS_TEMPLATE, HELIUS_HTTP_TEMPLATE, WALLET_PUBKEY, SOLANA_RPC


class HeliusStream(BaseStream):
    """
    Monitor wallet transactions via Helius WebSocket accountSubscribe.

    Maintains a list of pending TX signatures (registered by execution_engine).
    On every wallet account change notification, resolves their on-chain status
    and calls state._handle_tx_result() for each.
    """

    def __init__(self, state: StateEngine, execution_engine=None):
        super().__init__("HELIUS")
        self.state = state
        self.execution_engine = execution_engine  # for _handle_tx_result
        self._rpc_session = None

    @property
    def ws_uri(self) -> str:
        _, solana_wss = self.state.get_helius_urls()
        return solana_wss

    async def on_connected(self, ws):
        await ws.send(json.dumps({
            "jsonrpc": "2.0", "id": 1,
            "method": "accountSubscribe",
            "params": [
                WALLET_PUBKEY,
                {"encoding": "base64", "commitment": "processed"},
            ],
        }))
        print(f"  [HELIUS] Connected — watching wallet for TX confirmations.", flush=True)

        # Start heartbeat task
        asyncio.create_task(self._heartbeat_loop())

    async def on_rate_limited(self):
        """Called when a 429 is detected — rotate Helius API key."""
        new_key = self.state.rotate_helius_key()
        print(f"  [HELIUS] Rate limited — rotated to key {self.state.helius_key_idx}", flush=True)

    async def handle_message(self, raw: str):
        msg = json.loads(raw)
        # Skip subscription ID confirmation
        if "result" in msg and isinstance(msg.get("result"), int):
            return
        # Account change notification → resolve pending TXs
        if msg.get("method") == "accountNotification":
            await self._resolve()

    async def _resolve(self):
        """Check on-chain status of all pending signatures."""
        pending = self.state.get_pending_sigs_snapshot()
        if not pending:
            return

        sigs = list(pending.keys())
        if not sigs:
            return

        import requests
        http_url, _ = self.state.get_helius_urls()

        try:
            def _get():
                return requests.post(
                    http_url,
                    json={
                        "jsonrpc": "2.0", "id": 1,
                        "method": "getSignatureStatuses",
                        "params": [sigs, {"searchTransactionHistory": True}],
                    },
                    timeout=10,
                ).json()
            resp = await asyncio.to_thread(_get)
            values = resp.get("result", {}).get("value", [])
        except Exception as exc:
            return

        for sig, value in zip(sigs, values):
            if value is None:
                continue
            info = pending[sig]
            err = value.get("err")
            status = value.get("confirmationStatus", "")
            if err is not None or status in ("processed", "confirmed", "finalized"):
                # Resolve via execution engine
                if self.execution_engine:
                    self.execution_engine.handle_tx_result(sig, info, err)
                self.state.pop_pending_sig(sig)

    async def _heartbeat_loop(self):
        """Periodic cleanup for stale pending TXs (every 10s)."""
        while True:
            await asyncio.sleep(10)
            await self._resolve()
            await self._cleanup()

    async def _cleanup(self):
        """Expire pending TXs waiting more than 90 seconds."""
        now = time.time()
        stale = []
        with self.state._pending_sigs_lock:
            for sig, info in list(self.state.pending_sigs.items()):
                if now - info["registered_at"] > 90:
                    stale.append((sig, info))
        for sig, info in stale:
            self.state.pop_pending_sig(sig)
            symbol = info["symbol"]
            trade_type = info["trade_type"]
            mint = info["mint"]
            pos_backup = info.get("pos_backup")

            print(f"  [TX TIMEOUT]  {symbol} [{trade_type}]  sig={sig[:20]}…  no confirmation after 90s", flush=True)

            if trade_type == "SELL" and pos_backup:
                if self.state.is_failed_buy(mint):
                    print(f"  [SELL TIMEOUT] {symbol} — buy TX also failed; no tokens to restore.", flush=True)
                else:
                    if not self.state.has_position(mint):
                        pos_backup["closing"] = False
                        self.state.set_position(mint, pos_backup)
                    print(f"  [SELL TIMEOUT] {symbol} — position restored.", flush=True)
            elif trade_type == "BUY":
                self.state.mark_failed_buy(mint)
                print(f"  [BUY TIMEOUT] {symbol} — check wallet. Position left open.", flush=True)
