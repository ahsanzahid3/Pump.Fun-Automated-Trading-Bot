#!/usr/bin/env python3
"""
streams/pumpportal_stream.py — Token Ingestion & Fast Filter Network Feed

Subscribes to PumpPortal WebSocket for new token events and migration events.
This is the ONLY feed that carries is_mayhem_mode and initialBuy fields.
Tokens that pass fast filters are queued for metadata validation.
"""

import json
import ssl
import threading
import time
from datetime import datetime, timezone

from streams.base_stream import BaseStream, build_ssl_context
from config import PUMPPORTAL_WS_URI
from core.state import StateEngine
from core.audit_logger import audit_log
from core.candles import candles

# pumpfun.dulyhired.com serves a valid certificate — keep verification on.
_DEFAULT_SSL = build_ssl_context()


class PumpPortalStream(BaseStream):
    """
    Connects to pumpfun.dulyhired.com, subscribes to newToken + migration.

    Responsibilities:
      1. Write every event to CSV
      2. Apply entry filters (mayhem mode, creator initial buy > 450M, URI checks)
      3. Queue passing tokens for background metadata validation
      4. Queue passing tokens for background metadata validation
    """

    def __init__(self, state: StateEngine, csv_manager, on_token_queued=None):
        super().__init__("PUMPPORTAL")
        self.state = state
        self.csv = csv_manager
        self.on_token_queued = on_token_queued  # callback(item) for metadata worker
        self._ws = None

    @property
    def ws_uri(self) -> str:
        return PUMPPORTAL_WS_URI

    @property
    def ssl_context(self):
        return _DEFAULT_SSL

    async def on_connected(self, ws):
        self._ws = ws
        await ws.send(json.dumps({"method": "subscribeNewToken"}))
        await ws.send(json.dumps({"method": "subscribeMigration"}))
        print(f"  [PUMPAPI] Connected — listening for new tokens + migrations.", flush=True)

    async def handle_message(self, raw: str):
        data = json.loads(raw)

        # Block-0 statistics arrive right after the slot closes.
        if data.get("txType") == "create_stats":
            candles.set_meta(data.get("mint", ""), data.get("devPct"), data.get("block0Pct"))
            return

        # Only SOL/WSOL pairs are traded here; other quote mints are ignored.
        if data.get("isSolQuote") is False:
            return

        mint = data.get("mint", "")
        if not mint:
            return

        if not mint.endswith("pump"):
            return

        # ── CSV Logging ──────────────────────────────────────────────────────
        self.csv.append_new_token(data)

        if data.get("devBuyPct") is not None:
            candles.set_meta(mint, dev_pct=data.get("devBuyPct"))

        symbol = data.get("symbol", "?")
        creator_check = data.get("traderPublicKey") or data.get("creator") or ""
        is_migration = data.get("txType") == "migrate"

        # ── Log token arrival ────────────────────────────────────────────────
        sol_amount = 0
        try:
            sol_amount = float(data.get("solAmount", 0))
        except (ValueError, TypeError):
            pass
        self.state.log_token_event(mint, symbol, creator_check, "INCOMING",
                                   detail="", mc_usd=sol_amount)

        # ── Blacklist filter ─────────────────────────────────────────────────
        if creator_check:
            if self.state.is_creator_blacklisted(creator_check):
                audit_log("BLACKLIST", symbol, mint, "BLACKLISTED_CREATOR", f"creator {creator_check[:12]}..")
                # print(f"  [BLACKLIST] Blocked {symbol} — creator blacklisted ({creator_check[:12]}..)", flush=True)
                self.state.log_token_event(mint, symbol, creator_check, "FILTERED",
                                           status="BLACKLISTED", reason="BLACKLISTED_CREATOR",
                                           detail=f"creator {creator_check[:12]}.. blacklisted")
                return

        # ── Mint blacklist check ─────────────────────────────────────────────
        if self.state.is_mint_blacklisted(mint):
            audit_log("BLACKLIST", symbol, mint, "BLACKLISTED_MINT", "mint is blacklisted")
            # print(f"  [BLACKLIST] Blocked {symbol} — mint blacklisted", flush=True)
            self.state.log_token_event(mint, symbol, creator_check, "FILTERED",
                                       status="BLACKLISTED", reason="BLACKLISTED_MINT")
            return

        if is_migration:
            await self._handle_migration(mint, symbol, data, creator_check)
            return

        await self._handle_new_token(mint, symbol, data, creator_check)

    async def _handle_migration(self, mint: str, symbol: str, data: dict,
                                creator_check: str):
        """Process a migration event."""
        creator = data.get("traderPublicKey") or data.get("creator")
        if creator:
            self.state.set_creator(mint, creator)

        active_mints = self.state.get_position_mints()
        watchlist = self.state.get_watchlist()
        if mint not in watchlist:
            now_ts = time.time()
            # TTL eviction
            stale = [
                m for m, e in watchlist.items()
                if m not in active_mints
                and now_ts - e.get("created_at", now_ts) > 600
            ]
            for m in stale:
                self.state.pop_watchlist(m)
            if stale:
                print(f"  [WATCHLIST] Evicted {len(stale)} stale entries", flush=True)

            self.state.set_watchlist_entry(mint, {
                "symbol": symbol,
                "buy_pending": False,
                "created_at": now_ts,
                "creator": creator or "",
                "migrated": True,
            })
            self.state.log_token_event(mint, symbol, creator or "", "WATCHLIST",
                                       status="MIGRATED",
                                       detail="graduated token — Raydium pool")
            wl_len = len(self.state.get_watchlist())
            audit_log("MIGRATED", symbol, mint, "GRADUATED_RAYDIUM", f"{wl_len} watching")
            print(f"  [MIGRATED] {symbol}  mint={mint[:14]}…  graduated → Raydium  ({wl_len} watching)", flush=True)

    async def _handle_new_token(self, mint: str, symbol: str, data: dict,
                                creator_check: str):
        """Process a new token event with fast filters."""
# All filters disabled - bounty-only mode
        uri = data.get("uri", "")
        if not uri.startswith("https://ipfs.io/ipfs/"):
            audit_log("FILTER", symbol, mint, "NON_IPFS_URI", uri[:120])
            # print(f"  [FILTER] Skipped {symbol} — non-IPFS URI ({uri[:60]}…)", flush=True)
            self.state.set_creation_filtered(mint, {"symbol": symbol, "reason": "NON_IPFS_URI", "detail": uri[:120]})
            self.state.log_token_event(mint, symbol, creator_check, "FILTERED",
                                       status="CREATION_FILTER", reason="NON_IPFS_URI",
                                       detail=uri[:120])
            return

        # Filter: initial SOL amount > 10
        sol_amount = data.get("solAmount")
        if sol_amount is not None:
            try:
                sa = float(sol_amount)
                if sa > 10:
                    audit_log("FILTER", symbol, mint, "HIGH_SOL_AMOUNT", f"{sa:.2f} SOL > 10 limit")
                    # print(f"  [FILTER] Skipped {symbol} — initial SOL {sa:.2f} > 10", flush=True)
                    self.state.set_creation_filtered(mint, {"symbol": symbol, "reason": "HIGH_SOL_AMOUNT",
                                                            "detail": f"{sa:.2f} SOL"})
                    self.state.log_token_event(mint, symbol, creator_check, "FILTERED",
                                               status="CREATION_FILTER", reason="HIGH_SOL_AMOUNT",
                                               detail=f"{sa:.2f} SOL (limit 10)")
                    return
            except (ValueError, TypeError):
                pass

        # ── Cache creator ────────────────────────────────────────────────────
        creator = data.get("traderPublicKey") or data.get("creator")
        if creator:
            self.state.set_creator(mint, creator)

        # ── Queue for metadata validation ────────────────────────────────────
        item = {
            "mint": mint,
            "symbol": symbol,
            "coin_name": data.get("name", symbol),
            "uri": uri,
            "creator": creator or "",
            "data": data,
            "timestamp": time.time(),
        }
        self.state.append_metadata(item)

    async def on_rate_limited(self):
        """Called when a 429 is detected — no-op for PumpPortal."""
        pass
