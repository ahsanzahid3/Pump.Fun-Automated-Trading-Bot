#!/usr/bin/env python3
"""
streams/pumpportal_stream.py — Token Ingestion & Fast Filter Network Feed

Subscribes to PumpPortal WebSocket for new token events and migration events.
This is the ONLY feed that carries is_mayhem_mode and initialBuy fields.
Tokens that pass fast filters are queued for metadata validation.
"""

import json
import threading
import time
from datetime import datetime, timezone

from streams.base_stream import BaseStream
from config import PUMPPORTAL_WS_URI
from core.state import StateEngine
from core.audit_logger import audit_log


class PumpPortalStream(BaseStream):
    """
    Connects to PumpPortal WS, subscribes to newToken + migration + newTrade.

    Responsibilities:
      1. Write every event to CSV
      2. Apply entry filters (mayhem mode, creator initial buy > 450M, URI checks)
      3. Queue passing tokens for background metadata validation
      4. Track bundle trades for Jito bundle detection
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

    async def on_connected(self, ws):
        self._ws = ws
        await ws.send(json.dumps({"method": "subscribeNewToken"}))
        await ws.send(json.dumps({"method": "subscribeMigration"}))
        await ws.send(json.dumps({"method": "subscribeNewTrade"}))
        print(f"  [PUMPPORTAL] Connected — listening for new tokens + migrations + trades.", flush=True)

    async def handle_message(self, raw: str):
        data = json.loads(raw)
        mint = data.get("mint", "")
        if not mint:
            return

        # ── Trade Events (subscribeNewTrade) ─────────────────────────────────
        evt_type = data.get("type", "")
        if evt_type in ("buy", "sell"):
            self._handle_trade_event(mint, data, evt_type)
            return

        if not mint.endswith("pump"):
            return

        # ── CSV Logging ──────────────────────────────────────────────────────
        self.csv.append_new_token(data)

        symbol = data.get("symbol", "?")
        creator_check = data.get("traderPublicKey") or data.get("creator") or ""
        is_migration = not data.get("bondingCurveKey")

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
                print(f"  [BLACKLIST] Blocked {symbol} — creator blacklisted ({creator_check[:12]}..)", flush=True)
                self.state.log_token_event(mint, symbol, creator_check, "FILTERED",
                                           status="BLACKLISTED", reason="BLACKLISTED_CREATOR",
                                           detail=f"creator {creator_check[:12]}.. blacklisted")
                return

            # Master wallet filter
            funder = self.state.get_funder(creator_check)
            if funder and self.state.is_master_wallet(funder):
                audit_log("BLACKLIST", symbol, mint, "MASTER_WALLET_FUNDED", f"funder {funder[:10]}..")
                print(f"  [BLACKLIST] Blocked {symbol} — master-funded ({funder[:10]}..)", flush=True)
                self.state.log_token_event(mint, symbol, creator_check, "FILTERED",
                                           status="BLACKLISTED", reason="MASTER_WALLET_FUNDED",
                                           detail=f"funded by master {funder[:10]}..")
                return

            # Live Helius lookup
            if not self.state.has_helius_funder(creator_check):
                helius_funder = self.state.get_helius_funder(creator_check)
                if helius_funder and self.state.is_master_wallet(helius_funder):
                    audit_log("BLACKLIST", symbol, mint, "MASTER_WALLET_FUNDED", f"live funder {helius_funder[:10]}..")
                    print(f"  [BLACKLIST] Blocked {symbol} — master-funded (live: {helius_funder[:10]}..)", flush=True)
                    self.state.log_token_event(mint, symbol, creator_check, "FILTERED",
                                               status="BLACKLISTED", reason="MASTER_WALLET_FUNDED",
                                               detail=f"live: funded by master {helius_funder[:10]}..")
                    return

        # ── Mint blacklist check ─────────────────────────────────────────────
        if self.state.is_mint_blacklisted(mint):
            audit_log("BLACKLIST", symbol, mint, "BLACKLISTED_MINT", "mint is blacklisted")
            print(f"  [BLACKLIST] Blocked {symbol} — mint blacklisted", flush=True)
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

        # ── FAST FILTERS ─────────────────────────────────────────────────────

        # Filter: mayhem mode
        is_mayhem = (
            data.get("is_mayhem_mode") is True
            or str(data.get("is_mayhem_mode", "")).lower() in ("true", "1")
        )
        if is_mayhem:
            audit_log("FILTER", symbol, mint, "MAYHEM_MODE", "mayhem mode")
            print(f"  [FILTER] Skipped {symbol} — mayhem mode", flush=True)
            self.state.set_creation_filtered(mint, {"symbol": symbol, "reason": "MAYHEM_MODE", "detail": "mayhem mode"})
            self.state.log_token_event(mint, symbol, creator_check, "FILTERED",
                                       status="CREATION_FILTER", reason="MAYHEM_MODE")
            return

        # Filter: initial buy > 450M
        initial_buy_raw = data.get("initialBuy")
        if initial_buy_raw is not None:
            try:
                ib = float(initial_buy_raw)
                if ib > 450_000_000:
                    audit_log("FILTER", symbol, mint, "HIGH_INITIAL_BUY", f"creator bought {ib:,.0f} coins")
                    print(f"  [FILTER] Skipped {symbol} — creator bought {ib:,.0f} coins (>450M)", flush=True)
                    self.state.set_creation_filtered(mint, {"symbol": symbol, "reason": "HIGH_INITIAL_BUY",
                                                            "detail": f"creator bought {ib:,.0f} coins"})
                    self.state.log_token_event(mint, symbol, creator_check, "FILTERED",
                                               status="CREATION_FILTER", reason="HIGH_INITIAL_BUY",
                                               detail=f"creator bought {ib:,.0f} coins")
                    return
            except (ValueError, TypeError):
                pass

        # Filter: Jito bundle detection
        if self.state.is_bundle_flagged(mint):
            audit_log("FILTER", symbol, mint, "JITO_BUNDLE", "3+ buys >=5 SOL in first second")
            print(f"  [FILTER] Skipped {symbol} — Jito bundle detected", flush=True)
            self.state.set_creation_filtered(mint, {"symbol": symbol, "reason": "JITO_BUNDLE",
                                                    "detail": "3+ buys of ≥5 SOL in first second"})
            self.state.log_token_event(mint, symbol, creator_check, "FILTERED",
                                       status="CREATION_FILTER", reason="JITO_BUNDLE")
            return

        # Filter: URI must be official IPFS
        uri = data.get("uri", "")
        if not uri.startswith("https://ipfs.io/ipfs/"):
            audit_log("FILTER", symbol, mint, "NON_IPFS_URI", uri[:120])
            print(f"  [FILTER] Skipped {symbol} — non-IPFS URI ({uri[:60]}…)", flush=True)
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
                    print(f"  [FILTER] Skipped {symbol} — initial SOL {sa:.2f} > 10", flush=True)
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

    def _handle_trade_event(self, mint: str, data: dict, evt_type: str):
        """Track trades for bundle detection."""
        sol = data.get("solAmount", 0)
        try:
            sol = float(sol)
        except (ValueError, TypeError):
            sol = 0
        now_ts = time.time()

        recent = self.state.add_bundle_trade(mint, {"ts": now_ts, "sol": sol, "type": evt_type})

        if evt_type == "buy":
            recent_buys = [
                t for t in recent
                if t["type"] == "buy"
                and now_ts - t["ts"] <= 1.0
                and t["sol"] >= 5.0
            ]
            if len(recent_buys) >= 3 and not self.state.is_bundle_flagged(mint):
                self.state.flag_bundle(mint)
                print(f"  [BUNDLE] Flagged {mint[:14]}… — {len(recent_buys)} buys of ≥5 SOL in 1 second", flush=True)

    async def on_rate_limited(self):
        """Called when a 429 is detected — no-op for PumpPortal."""
        pass
