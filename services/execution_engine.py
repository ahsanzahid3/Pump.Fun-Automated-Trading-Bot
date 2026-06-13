#!/usr/bin/env python3
"""
services/execution_engine.py — 100ms Iterative Decision, Risk, & Order Routine

Establishes a dedicated processing environment running on a strict 100ms tick
interval loop. On every tick it snapshots indicators from StateEngine, evaluates
target limits, trailing stops, and volume shifts completely in memory, then
dispatches transaction orders through targeted API calls when conditions are met.

Responsibilities:
  1. Pre-warm PumpPortal connection when tokens approach entry MC
  2. Monitor-mode guard: clear when MC drops back below entry
  3. _check_entry() — auto-buy when entry MC is crossed
  4. Log creation-filtered tokens that cross entry MC
  5. _check_exit() — trailing stop / target sell
  6. Crash detection → auto-blacklist
  7. Website scan during buy delay
  8. Handle TX results (confirmations/failures)
"""

import asyncio
import json
import threading
import time
import urllib.request
import urllib.error
import re
from datetime import datetime, timezone
from urllib.parse import urlparse

from config import (
    TRADE_URL, API_BASE, SOLANA_RPC, BROWSER_HEADERS,
    PUMP_AMM_THRESHOLD, WALLET_PUBKEY, WALLET_CACHE_TTL,
    COINGECKO_URL, CRASH_FLOOR_MC, CRASH_WINDOW_SECONDS,
    SELL_RATE_LIMIT_COOLDOWN,
)
from core.state import StateEngine
from core.audit_logger import audit_log
from services.jito_worker import JitoPrefilter

# Well-known addresses that commonly appear on token websites (swap links, etc.)
# and should NOT be treated as suspicious mint mismatches.
BENIGN_ADDRESSES: set = {
    "So11111111111111111111111111111111111111112",  # WSOL / Wrapped SOL
}


def scan_website_for_mint(mint: str, website_url: str, symbol: str, state: StateEngine) -> tuple:
    """
    Scan a token's website HTML for mint/pump.fun verification.
    Updates the watchlist entry via state.update_watchlist().
    Returns (website_verified: bool | None, mint_mismatch: str | None).

    Intended to run in a daemon thread — blocks for up to ~5s on HTTP fetch.
    """
    if not website_url or not website_url.startswith("http"):
        state.update_watchlist(mint, website_scanned=True, website_verified=True)
        return True, None
    try:
        req = urllib.request.Request(website_url, headers=BROWSER_HEADERS)
        with urllib.request.urlopen(req, timeout=5) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
        html_lower = html.lower()
        mint_lower = mint.lower()

        # scan for Solana addresses, filtering out benign/well-known ones (WSOL etc.)
        address_pattern = re.compile(r'[1-9A-HJ-NP-Za-km-z]{32,44}')
        found = address_pattern.findall(html)
        significant = [a for a in found if a not in BENIGN_ADDRESSES]
        own_seen = any(a.lower() == mint_lower for a in significant)
        mismatched = None
        if not own_seen:
            mismatches = [a for a in significant if a.lower() != mint_lower]
            mismatched = mismatches[0] if mismatches else None

        if mint_lower in html_lower or "pump.fun" in html_lower:
            state.update_watchlist(mint, website_scanned=True, website_verified=True,
                                   mint_mismatch=mismatched)
            if mismatched:
                print(f"  [SITE] {symbol} \u2014 WARNING: website has DIFFERENT mint: {mismatched[:12]}...", flush=True)
            else:
                print(f"  [SITE] {symbol} \u2014 website OK", flush=True)
            return True, mismatched
        else:
            state.update_watchlist(mint, website_scanned=True, website_verified=False,
                                   mint_mismatch=mismatched)
            if mismatched:
                print(f"  [SITE] {symbol} \u2014 FAILED: wrong mint {mismatched[:12]}...", flush=True)
            else:
                print(f"  [SITE] {symbol} \u2014 FAILED: no mint/pump.fun reference", flush=True)
            return False, mismatched
    except Exception:
        state.update_watchlist(mint, website_scanned=True, website_verified=False)
        return False, None


class ExecutionEngine:
    """
    High-frequency trade processor running at 100ms intervals.

    Uses a requests.Session with connection pooling for PumpPortal API calls
    to minimize latency on buy/sell operations.
    """

    def __init__(self, state: StateEngine, csv_manager, json_manager):
        self.state = state
        self.csv = csv_manager
        self.json_mgr = json_manager

        # ── Jito prefilter (pre-buy, self-contained) ────────────────────────
        self.jito_prefilter = JitoPrefilter(state)
        self.jito_prefilter.start()
        # Expose on state so metadata worker can queue tokens
        state.jito_prefilter = self.jito_prefilter

        self._trade_session = None
        self._rpc_session = None
        self._init_sessions()

    def _init_sessions(self):
        import requests
        self._trade_session = requests.Session()
        adapter = requests.adapters.HTTPAdapter(pool_connections=20, pool_maxsize=20)
        self._trade_session.mount('https://', adapter)
        self._rpc_session = requests.Session()

    async def run(self):
        """100ms decision loop."""
        print("  [EXEC ENGINE] Starting 100ms decision loop...", flush=True)
        while True:
            await asyncio.sleep(0.1)
            try:
                await self._tick()
            except Exception as e:
                print(f"  [EXEC ENGINE] Tick error: {e}", flush=True)

    async def _tick(self):
        """One iteration of the decision loop."""
        entry_mc = self.state.get_setting("entry_mc_usd") or 25000

        # ── 1. Watchlist → entry check ───────────────────────────────────────
        watchlist = self.state.get_watchlist_items()
        pos_mints = self.state.get_position_mints()
        now = time.time()

        for mint, wl_entry in watchlist:
            if mint in pos_mints:
                continue
            cached = self.state.get_price(mint)
            if not cached:
                continue
            mc = cached["usd_market_cap"]

            # Pre-warm TCP/TLS when MC is close to entry
            warm_lo = entry_mc * 0.92
            warm_hi = entry_mc * 1.04
            if warm_lo <= mc <= warm_hi:
                self._prewarm_connection()

            # Clear monitor-mode guard
            if mc < entry_mc:
                self.state.discard_monitor_seen(mint)

            # ── Delayed buy handler ──────────────────────────────────────────
            if wl_entry.get("buy_pending") and wl_entry.get("buy_delay_until"):
                self._handle_delayed_buy(mint, wl_entry, mc, entry_mc, now)
                continue

            # ── Crash detection → auto-blacklist ────────────────────────────
            self._check_crash(mint, wl_entry, mc, entry_mc, now)

            # Auto-entry (skip migration tokens)
            if wl_entry.get("migrated"):
                continue
            self._check_entry(mint, wl_entry["symbol"], mc, entry_mc)

            # Log creation-filtered tokens crossing entry MC
            if mc >= entry_mc:
                cf = self.state.get_creation_filtered(mint)
                if cf:
                    self.csv.append_filtered(mint, cf["symbol"], mc, cf["reason"], cf["detail"])

        # ── 2a. Jito bundle override — emergency sell ─────────────────────────
        for mint in list(self.state.get_position_mints()):
            if self.state.is_jito_detected(mint):
                pos = self.state.get_position(mint)
                if pos and not pos.get("closing"):
                    cached = self.state.get_price(mint)
                    mc = cached["usd_market_cap"] if cached else 0
                    symbol = pos.get("symbol", "?")
                    print(f"  !! [JITO EMERGENCY SELL] {symbol} — Jito bundle detected post-buy, selling immediately", flush=True)
                    audit_log("JITO_BUNDLE", symbol, mint, "EMERGENCY_SELL",
                              f"Jito bundle detected after buy, MC=${mc:,.0f}")
                    self._try_close(mint, mc, "JITO_BUNDLE")

        # ── 2b. Open positions → exit check ─────────────────────────────────
        for mint in self.state.get_position_mints():
            cached = self.state.get_price(mint)
            if cached:
                self._check_exit(mint, cached["usd_market_cap"])

        # ── 3. NO_MOVEMENT check ────────────────────────────────────────────
        for mint in self.state.get_position_mints():
            pos = self.state.get_position(mint)
            if not pos or pos.get("closing"):
                continue
            cached = self.state.get_price(mint)
            if not cached:
                continue
            last_up = cached.get("last_updated", 0)
            if last_up > 0 and (now - last_up) >= 8.0:
                mc = cached["usd_market_cap"]
                print(f"  [NO MOVEMENT] {pos.get('symbol', '?')} — no price update for "
                      f"{(now - last_up):.1f}s, auto-selling", flush=True)
                self._try_close(mint, mc, "NO_MOVEMENT")

    # ── Entry Logic ───────────────────────────────────────────────────────────
    def _check_entry(self, mint: str, symbol: str, mc_usd: float, entry_mc: float):
        """Fire a buy if entry conditions are met."""
        if mc_usd < entry_mc:
            return

        mode = self.state.get_mode()
        if mode != "execute":
            if not self.state.was_filter_logged(mint):
                self.state.mark_filter_logged(mint)
                self.csv.append_filtered(mint, symbol, mc_usd, "MONITOR_MODE",
                                         f"entry_mc=${entry_mc:,.0f} (switch to Execute to trade)")
                self.state.log_token_event(mint, symbol, "", "FILTERED",
                                           status="ENTRY_FILTER", reason="MONITOR_MODE",
                                           detail=f"crossed entry ${entry_mc:,.0f} but in monitor mode",
                                           mc_usd=mc_usd)
                self.state.add_monitor_seen(mint)
            return

        if self.state.is_monitor_seen(mint):
            return  # stale from monitor mode

        # ── Jito prefilter gate ─────────────────────────────────────────────
        if not self.state.is_jito_clean(mint):
            if self.state.is_jito_detected(mint):
                # Already flagged — skip silently (was removed from watchlist)
                return
            if not self.state.is_jito_timeout(mint):
                # Still being actively checked (5s wait + 15s verify window)
                return
            # TIMEOUT — 20s expired with no definitive result.
            # Allow buy despite uncertainty; post-buy safety net handles
            # any late Jito detection.

        entry = self.state.get_watchlist_entry(mint)
        if entry is None:
            return
        if entry.get("buy_pending"):
            self.csv.append_filtered(mint, symbol, mc_usd, "BUY_ALREADY_PENDING")
            return

        cooldown = entry.get("buy_cooldown_until", 0)
        if cooldown and time.time() < cooldown:
            return

        if self.state.has_position(mint):
            self.csv.append_filtered(mint, symbol, mc_usd, "ALREADY_IN_POSITION")
            return

        # Check buy delay
        delay = self.state.get_setting("buy_delay_seconds") or 0
        if delay > 0:
            self.state.update_watchlist(mint, buy_pending=True,
                                        buy_delay_until=time.time() + delay)
            self.state.log_token_event(mint, symbol, "", "DELAYED",
                                       status="ENTRY_CROSSED",
                                       reason=f"buy_delay_{delay}s",
                                       detail=f"MC=${mc_usd:,.0f} >= entry=${entry_mc:,.0f}, waiting {delay}s",
                                       mc_usd=mc_usd)
            print(f"  [BUY DELAY] {symbol}  MC=${mc_usd:,.0f}  waiting {delay}s...", flush=True)
            return

        self.state.update_watchlist(mint, buy_pending=True)
        print(f"  [AUTO-BUY] {symbol}  MC=${mc_usd:,.0f} >= entry=${entry_mc:,.0f}", flush=True)
        threading.Thread(target=self.execute_buy, args=(mint, symbol, mc_usd), daemon=True).start()

    def _handle_delayed_buy(self, mint: str, wl_entry: dict, mc: float,
                            entry_mc: float, now: float):
        """Check if delayed buy should fire or be cancelled."""
        symbol = wl_entry.get("symbol", "?")
        website_url = wl_entry.get("website_url", "")

        # Website scan (fires once during delay)
        if website_url and not wl_entry.get("website_scanned"):
            self.state.update_watchlist(mint, website_scanned=True)
            threading.Thread(
                target=self._scan_website_sync,
                args=(mint, website_url, wl_entry.get("creator", ""), symbol),
                daemon=True,
            ).start()

        mm_addr = wl_entry.get("mint_mismatch")
        if wl_entry.get("website_verified") is False or mm_addr:
            self._cancel_delayed_buy(mint, wl_entry, mc, symbol, mm_addr)
            return

        if website_url and wl_entry.get("website_scanned") and wl_entry.get("website_verified") is None:
            return  # scan still running

        if now >= wl_entry.get("buy_delay_until", 0):
            entry = self.state.get_watchlist_entry(mint)
            if not entry or not entry.get("buy_delay_until"):
                return
            wv = entry.get("website_verified")
            mm = entry.get("mint_mismatch")
            if website_url and (wv is False or mm):
                self._cancel_delayed_buy(mint, entry, mc, symbol, mm)
                return
            del entry["buy_delay_until"]
            if mc >= entry_mc:
                entry["buy_pending"] = True
                self.state.log_token_event(mint, symbol, wl_entry.get("creator", ""), "DELAYED",
                                           status="BUYING", reason="delay_expired",
                                           detail=f"buying at ${mc:,.0f}", mc_usd=mc)
                print(f"  [DELAY EXPIRED] {symbol} - buying at ${mc:,.0f}", flush=True)
                threading.Thread(target=self.execute_buy, args=(mint, symbol, mc), daemon=True).start()
            else:
                entry["buy_pending"] = False
                self.state.log_token_event(mint, symbol, wl_entry.get("creator", ""), "FILTERED",
                                           status="ENTRY_FILTER", reason="DELAY_CANCELLED",
                                           detail=f"price dropped to ${mc:,.0f}", mc_usd=mc)
                print(f"  [DELAY EXPIRED] {symbol} - price ${mc:,.0f} below ${entry_mc:,.0f}, cancelled", flush=True)

    def _cancel_delayed_buy(self, mint: str, entry: dict, mc: float,
                            symbol: str, mm_addr: str = None):
        """Remove a token from watchlist after failed website scan."""
        self.state.pop_watchlist(mint)
        if mm_addr:
            creator_wallet = entry.get("creator", "")
            if creator_wallet:
                self.state.blacklist_creator(creator_wallet)
                self.csv.append_blacklist(creator_wallet, "creator", mint,
                                          "WRONG_MINT_ON_SITE", entry.get("symbol", ""))
                print(f"  [BLACKLIST ADDED] {symbol} — creator {creator_wallet[:12]}.. blacklisted", flush=True)
            self.state.append_removed_token({
                "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
                "symbol": symbol, "mint": mint, "final_mc": mc, "peak_ath": mc,
                "reason": f"WRONG_MINT_ON_SITE: different mint address ({mm_addr[:12]}..)",
            })
            print(f"  [REMOVED] {symbol} — website has DIFFERENT mint, creator blacklisted", flush=True)
        else:
            self.state.append_removed_token({
                "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
                "symbol": symbol, "mint": mint, "final_mc": mc, "peak_ath": mc,
                "reason": "SITE_SCAN_FAILED: website doesn't mention mint or pump.fun",
            })
            print(f"  [REMOVED] {symbol} — website scan failed", flush=True)
        self.state.log_token_event(mint, symbol, entry.get("creator", ""), "FILTERED",
                                   status="ENTRY_FILTER", reason="SITE_SCAN_FAILED",
                                   detail=mm_addr, mc_usd=mc)

    # ── Exit Logic ────────────────────────────────────────────────────────────
    def _check_exit(self, mint: str, mc_usd: float):
        """Evaluate trailing stop / target sell for an open position."""
        pos = self.state.get_position(mint)
        if pos is None or pos.get("closing"):
            return
        if pos.get("mc_confirmed") is None:
            return

        retry_after = pos.get("sell_retry_after", 0)
        if retry_after and time.time() < retry_after:
            return

        # Update peak + trailing stop
        if mc_usd > pos.get("peak_mc", 0):
            sl_pct = self.state.get_setting("stop_loss_pct") or 30
            self.state.update_position(mint, peak_mc=mc_usd,
                                       stop_mc=mc_usd * (1.0 - sl_pct / 100.0))

        pos = self.state.get_position(mint)
        if pos is None:
            return
        stop_mc = pos.get("stop_mc", 0)

        target_mc = self.state.get_setting("target_mc_usd") or 0
        target_profit_pct = self.state.get_setting("target_profit_pct") or 0
        trail_after_tp = self.state.get_setting("trail_after_tp_pct") or 0

        # MC target check
        if target_mc > 0 and mc_usd >= target_mc:
            self._try_close(mint, mc_usd, "TARGET")
            return

        # Skip TP/trail while buy TX is pending
        if pos.get("buy_pending"):
            return

        # Trail-after-TP
        if target_profit_pct > 0 and trail_after_tp > 0:
            mc_at_buy = pos.get("mc_at_buy", 0)
            if mc_at_buy > 0:
                profit_target = mc_at_buy * (1.0 + target_profit_pct / 100.0)
                if pos.get("tp_hit"):
                    if mc_usd > pos.get("tp_peak_mc", 0):
                        self.state.update_position(mint, tp_peak_mc=mc_usd,
                                                   tp_trail_mc=mc_usd * (1.0 - trail_after_tp / 100.0))
                    tp_trail = pos.get("tp_trail_mc", 0)
                    if tp_trail > 0 and mc_usd <= tp_trail:
                        self._try_close(mint, mc_usd, "TRAIL_AFTER_TP")
                        return
                elif mc_usd >= profit_target:
                    self.state.update_position(mint, tp_hit=True, tp_peak_mc=mc_usd,
                                               tp_trail_mc=mc_usd * (1.0 - trail_after_tp / 100.0))
                    print(f"  [TRAIL MODE] {pos.get('symbol', '?')} — "
                          f"TP +{target_profit_pct:.0f}% hit at ${mc_usd:,.0f}, "
                          f"trail at ${pos.get('tp_trail_mc', 0):,.0f}", flush=True)
                    return

        # Profit % target
        if target_profit_pct > 0 and trail_after_tp <= 0:
            mc_at_buy = pos.get("mc_at_buy", 0)
            if mc_at_buy > 0 and mc_usd >= mc_at_buy * (1.0 + target_profit_pct / 100.0):
                self._try_close(mint, mc_usd, f"PROFIT_{target_profit_pct:.0f}%")
                return

        # Trailing stop
        if stop_mc > 0 and mc_usd <= stop_mc:
            self._try_close(mint, mc_usd, "STOP")

    def _try_close(self, mint: str, mc_usd: float, reason: str) -> bool:
        """Atomically mark position as closing and fire sell."""
        pos = self.state.get_position(mint)
        if not pos or pos.get("closing"):
            return False
        self.state.update_position(mint, closing=True)
        symbol = pos.get("symbol", mint[:8])
        entry_mc = pos.get("mc_at_buy", 0)
        audit_log("AUTO_SELL", symbol, mint, reason, f"MC=${mc_usd:,.0f}")
        print(f"  [AUTO-SELL] {symbol}  reason={reason}  MC=${mc_usd:,.0f}", flush=True)
        # Write to winners_losers.csv with sell reason, entry MC, exit MC
        try:
            self.csv.append_trade({
                "symbol": symbol,
                "mint": mint,
                "result": "loser" if mc_usd <= entry_mc else "winner",
                "sellReason": reason,
                "entryMc": f"${entry_mc:,.0f}",
                "exitMc": f"${mc_usd:,.0f}",
                "traderPublicKey": pos.get("traderPublicKey", ""),
                "solAmount": str(pos.get("buy_sol", "")),
            })
        except Exception as exc:
            print(f"  [WARN] Failed to write trade CSV: {exc}", flush=True)
        threading.Thread(target=self.execute_sell, args=(mint, mc_usd), daemon=True).start()
        return True

    # ── Buy Execution ─────────────────────────────────────────────────────────
    def execute_buy(self, mint: str, symbol: str, mc_usd: float) -> dict:
        """Fire a buy for mint and record open position."""
        if self.state.has_position(mint):
            return {"error": "already in position"}

        settings = self.state.get_settings()
        base_payload = {
            "action": "buy",
            "mint": mint,
            "amount": str(settings.get("buy_amount_sol", 0.007)),
            "denominatedInSol": "true",
            "slippage": 1000,
        }
        base_payload.update(self._fee_fields(settings))

        is_migrated = False
        entry = self.state.get_watchlist_entry(mint)
        if entry:
            is_migrated = entry.get("migrated", False) or (mc_usd >= PUMP_AMM_THRESHOLD)

        if is_migrated:
            pool_sequence = ["pump-amm", "auto"]
        elif mc_usd >= PUMP_AMM_THRESHOLD:
            pool_sequence = ["pump-amm", "pump", "auto"]
        else:
            pool_sequence = ["pump", "pump-amm", "auto"]

        sig, result = "", {}
        for pool in pool_sequence:
            result = self._send_trade_sync({**base_payload, "pool": pool})
            sig = result.get("signature", "")
            if sig:
                print(f"  [BUY pool={pool}] {symbol} landed", flush=True)
                break
            print(f"  [BUY FALLBACK] {symbol}  {pool}={self._get_api_error(result)}", flush=True)

        if sig:
            creator = self.state.get_creator(mint) or ""
            if not creator:
                try:
                    req = urllib.request.Request(API_BASE + mint, headers=BROWSER_HEADERS)
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        coin_data = json.loads(resp.read())
                        creator = coin_data.get("creator") or ""
                        if creator:
                            self.state.set_creator(mint, creator)
                except Exception:
                    pass

            stop_mc = mc_usd * (1.0 - settings["stop_loss_pct"] / 100.0)
            target_mc = settings["target_mc_usd"]
            initial_peak = max(mc_usd, PUMP_AMM_THRESHOLD) if is_migrated else mc_usd

            self.state.set_position(mint, {
                "mint": mint,
                "symbol": symbol,
                "buy_sol": settings.get("buy_amount_sol", 0.007),
                "mc_at_buy": mc_usd,
                "mc_confirmed": None,
                "buy_time": datetime.now(timezone.utc).isoformat(),
                "buy_sig": sig,
                "creator": creator,
                "peak_mc": initial_peak,
                "stop_mc": stop_mc,
                "target_mc": target_mc,
                "closing": False,
                "migrated": is_migrated,
                "buy_pending": True,
            })

            self.state.register_pending_tx(sig, {
                "symbol": symbol, "trade_type": "BUY",
                "mint": mint, "pos_backup": None,
                "registered_at": time.time(),
            })

            migrated_note = "  [pump-amm pool]" if is_migrated else ""
            target_note = f"  target=${target_mc:,.0f}" if target_mc > 0 else "  target=trailing stop only"
            audit_log("BUY_OK", symbol, mint, f"MC=${mc_usd:,.0f}",
                     f"stop=${stop_mc:,.0f}{target_note}{migrated_note}")
            audit_log("BUY_FAIL", symbol, mint, "API_ERROR", self._get_api_error(result)[:100])
            print(f"  [BUY ✓] {symbol}  MC=${mc_usd:,.0f}  stop=${stop_mc:,.0f}{target_note}  "
                  f"sig={sig[:20]}…{migrated_note}", flush=True)

            self._log_trade("BUY", symbol, mint, mc_usd, sig,
                            f"stop=${stop_mc:,.0f}{target_note}{migrated_note}")
        else:
            print(f"  [BUY ✗] {symbol}  error={self._get_api_error(result)}", flush=True)

        return result

    # ── Sell Execution ────────────────────────────────────────────────────────
    def execute_sell(self, mint: str, mc_usd: float) -> dict:
        """Fire parallel sells for mint and record closed trade."""
        settings = self.state.get_settings()
        sell_parallel = int(settings.get("sell_parallel", 3))
        pos_snap = self.state.get_position(mint) or {}
        peak_mc = pos_snap.get("peak_mc", mc_usd)
        has_graduated = (peak_mc >= PUMP_AMM_THRESHOLD) or (mc_usd >= PUMP_AMM_THRESHOLD)

        pool_sequence = ("pump-amm", "auto", "pump") if has_graduated else ("pump", "pump-amm", "auto")

        payload = {
            "action": "sell",
            "mint": mint,
            "amount": "100%",
            "denominatedInSol": "false",
            "slippage": 90,
            "pool": pool_sequence[0],
        }
        payload.update(self._fee_fields(settings))

        TOKEN_NOT_FOUND = "could not find account"
        best, sig, assume_sold = {}, "", False

        for pool in pool_sequence:
            if pool != pool_sequence[0]:
                print(f"  [RETRY SELL] pool={pool}  (prev={payload['pool']}  err={self._get_api_error(best)})", flush=True)
            payload["pool"] = pool
            best = self._run_parallel_sell(dict(payload), sell_parallel)
            sig = best.get("signature", "")
            if sig:
                break
            if TOKEN_NOT_FOUND in self._get_api_error(best):
                assume_sold = True
                break

        if assume_sold:
            pos = self.state.pop_position(mint)
            if pos:
                self.state.append_closed_trade({
                    "symbol": pos["symbol"], "mint": mint,
                    "buy_sol": pos["buy_sol"], "mc_at_buy": pos["mc_at_buy"],
                    "mc_at_sell": mc_usd, "buy_time": pos["buy_time"],
                    "sell_time": datetime.now(timezone.utc).isoformat(),
                    "buy_sig": pos["buy_sig"],
                    "sell_sig": "(assumed sold — token account not found)",
                    "note": "Position closed: token account missing",
                })
            symbol = (pos or {}).get("symbol", mint[:8])
            audit_log("SELL_ASSUMED", symbol, mint, "TOKEN_ACCOUNT_MISSING", f"MC=${mc_usd:,.0f}")
            print(f"  [SELL ASSUMED] {symbol}  MC=${mc_usd:,.0f} — token account not found", flush=True)
            self.state.pop_watchlist(mint)
            return best

        if sig:
            pos = self.state.pop_position(mint)
            if pos:
                self.state.append_closed_trade({
                    "symbol": pos["symbol"], "mint": mint,
                    "buy_sol": pos["buy_sol"], "mc_at_buy": pos["mc_at_buy"],
                    "mc_at_sell": mc_usd, "buy_time": pos["buy_time"],
                    "sell_time": datetime.now(timezone.utc).isoformat(),
                    "buy_sig": pos["buy_sig"], "sell_sig": sig,
                    "note": "(tracking — check on-chain)",
                })
            symbol = (pos or {}).get("symbol", mint[:8])
            audit_log("SELL_OK", symbol, mint, f"MC=${mc_usd:,.0f}", f"sig={sig[:20]}…")
            print(f"  [SELL ✓] {symbol}  MC=${mc_usd:,.0f}  sig={sig[:20]}…", flush=True)

            self.state.register_pending_tx(sig, {
                "symbol": symbol, "trade_type": "SELL",
                "mint": mint, "pos_backup": pos,
                "registered_at": time.time(),
            })
            self.state.pop_watchlist(mint)
            self._log_trade("SELL", symbol, mint, mc_usd, sig)
        else:
            err_str = self._get_api_error(best)
            pos = self.state.get_position(mint)
            if pos:
                self.state.update_position(mint, closing=False)
                if "Over 50 failed" in err_str:
                    self.state.update_position(mint,
                                               sell_retry_after=time.time() + SELL_RATE_LIMIT_COOLDOWN)
            symbol = (pos or {}).get("symbol", mint[:8]) if pos else mint[:8]
            audit_log("SELL_FAIL", symbol, mint, "API_ERROR", err_str[:100])
            print(f"  [SELL ✗] {symbol}  error={err_str} — position kept open", flush=True)

        return best

    def _run_parallel_sell(self, payload: dict, count: int) -> dict:
        """Fire count parallel sell requests for the given pool."""
        results = [None] * count
        def _sell(idx):
            results[idx] = self._send_trade_sync(payload)
        ts = [threading.Thread(target=_sell, args=(i,), daemon=True) for i in range(count)]
        for t in ts: t.start()
        for t in ts: t.join()
        return next((r for r in results if r and r.get("signature")), results[0] or {})

    # ── TX Result Handler ────────────────────────────────────────────────────
    def handle_tx_result(self, signature: str, info: dict, err):
        """Called from HeliusStream when TX is confirmed or failed on-chain."""
        symbol = info["symbol"]
        trade_type = info["trade_type"]
        mint = info["mint"]
        pos_backup = info.get("pos_backup")

        if err is not None:
            self._handle_tx_failure(signature, info, err, symbol, trade_type, mint, pos_backup)
            return

        cached = self.state.get_price(mint)
        mc_usd = cached.get("usd_market_cap", 0) if cached else 0

        if trade_type == "BUY":
            # Compute real entry MC from on-chain data
            self._compute_real_entry_mc(mint, symbol, signature, mc_usd)
            self.state.update_position(mint, mc_confirmed=mc_usd, buy_pending=False)
            self.state.clear_failed_buy(mint)
            # Reset fail count in watchlist
            wl = self.state.get_watchlist_entry(mint)
            if wl:
                wl["buy_fail_count"] = 0
                wl.pop("buy_cooldown_until", None)

        audit_log("TX_CONFIRMED", symbol, mint, trade_type, f"sig={signature[:20]}… MC≈${mc_usd:,.0f}")
        print(f"  [TX CONFIRMED] {symbol} [{trade_type}]  sig={signature[:20]}…  MC≈${mc_usd:,.0f}", flush=True)

    def _handle_tx_failure(self, sig, info, err, symbol, trade_type, mint, pos_backup):
        """Handle on-chain TX failure."""
        audit_log("TX_FAILED", symbol, mint, trade_type, f"err={str(err)[:80]}")
        print(f"  [TX FAILED]  {symbol} [{trade_type}]  sig={sig[:20]}…  err={err}", flush=True)

        if trade_type == "BUY":
            self.state.mark_failed_buy(mint)
            self.state.pop_position(mint)
            wl = self.state.get_watchlist_entry(mint)
            if wl:
                fail_count = wl.get("buy_fail_count", 0) + 1
                wl["buy_fail_count"] = fail_count
                if fail_count >= 3:
                    self.state.pop_watchlist(mint)
                    audit_log("BUY_TX_FAILED", symbol, mint, f"EVICTED_{fail_count}fails", f"{fail_count} consecutive failures")
                    print(f"  [BUY TX FAILED] {symbol} — {fail_count} consecutive failures; evicted", flush=True)
                else:
                    wl["buy_pending"] = False
                    wl["buy_cooldown_until"] = time.time() + 15
                    audit_log("BUY_TX_FAILED", symbol, mint, f"ATTEMPT_{fail_count}of3", f"position removed, cooldown 15s")
                    print(f"  [BUY TX FAILED] {symbol} — position removed (attempt {fail_count}/3)", flush=True)

        elif trade_type == "SELL" and pos_backup:
            program_err = self._extract_program_error(err)
            if program_err == 6005:  # bonding curve complete
                if not self.state.is_failed_buy(mint):
                    pos_backup["migrated"] = True
                    pos_backup["peak_mc"] = max(pos_backup.get("peak_mc", 0), PUMP_AMM_THRESHOLD)
                    if not self.state.has_position(mint):
                        pos_backup["closing"] = False
                        pos_backup["sell_retry_after"] = time.time() + 5
                        self.state.set_position(mint, pos_backup)
                    audit_log("SELL_6005", symbol, mint, "BONDING_CURVE_COMPLETE", "retrying pump-amm")
                    print(f"  [SELL 6005] {symbol} — bonding curve complete; retrying pump-amm", flush=True)
                return

            self.state.mark_failed_buy(mint)
            print(f"  [SELL FAILED] {symbol} — error code={program_err}. Position NOT restored.", flush=True)

    def _compute_real_entry_mc(self, mint: str, symbol: str, signature: str, mc_usd: float):
        """Compute real entry MC from on-chain TX data after buy confirmation."""
        try:
            http_url, _ = self.state.get_helius_urls()
            tx_resp = self._rpc_session.post(
                http_url,
                json={
                    "jsonrpc": "2.0", "id": 1,
                    "method": "getTransaction",
                    "params": [signature, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 0}],
                },
                timeout=10,
            )
            tx_data = tx_resp.json().get("result")
            if not tx_data:
                return

            meta = tx_data.get("meta", {})
            pre_bal = meta.get("preTokenBalances", [])
            post_bal = meta.get("postTokenBalances", [])
            account_keys = tx_data.get("transaction", {}).get("message", {}).get("accountKeys", [])

            idx_to_pub = {idx: pub for idx, pub in enumerate(account_keys)}
            tokens_received = 0.0

            for post in post_bal:
                owner = post.get("owner", "")
                if owner != WALLET_PUBKEY:
                    acct_idx = post.get("accountIndex")
                    if idx_to_pub.get(acct_idx) != WALLET_PUBKEY:
                        continue
                pre_amount = 0.0
                for pre in pre_bal:
                    if pre.get("accountIndex") == post.get("accountIndex"):
                        pre_amount = float(pre.get("uiTokenAmount", {}).get("uiAmountString", 0) or 0)
                        break
                post_amount = float(post.get("uiTokenAmount", {}).get("uiAmountString", 0) or 0)
                delta = post_amount - pre_amount
                if delta > 0:
                    tokens_received = delta
                    break

            if tokens_received > 0:
                buy_amt = self.state.get_setting("buy_amount_sol") or 0.007
                price_per_token = (buy_amt or 0.0035) / tokens_received
                TOTAL_SUPPLY = 1_000_000_000
                entry_mc_sol = TOTAL_SUPPLY * price_per_token
                sol_price = self.state.get_sol_price()
                real_entry_mc = entry_mc_sol * sol_price

                pos = self.state.get_position(mint)
                if pos and real_entry_mc > 0:
                    old_mc = pos.get("mc_at_buy", 0)
                    sl_pct = self.state.get_setting("stop_loss_pct") or 30
                    new_stop = real_entry_mc * (1.0 - sl_pct / 100.0)
                    pos["mc_at_buy"] = real_entry_mc
                    pos["stop_mc"] = min(pos.get("stop_mc", new_stop), new_stop)
                    pos["peak_mc"] = max(pos.get("peak_mc", real_entry_mc), real_entry_mc)
                    audit_log("ENTRY_CORRECTED", symbol, mint, f"MC=${real_entry_mc:,.0f}", f"old=${old_mc:,.0f} stop=${new_stop:,.0f}")
                    print(f"  [ENTRY CORRECTED] {symbol} — mc_at_buy: ${old_mc:,.0f} → ${real_entry_mc:,.0f}  "
                          f"stop=${new_stop:,.0f}", flush=True)
        except Exception as exc:
            print(f"  [REAL ENTRY MC] Failed for {symbol}: {str(exc)[:80]}", flush=True)

    # ── Helpers ───────────────────────────────────────────────────────────────
    def _send_trade_sync(self, payload: dict) -> dict:
        """POST to PumpPortal trade API using persistent Session."""
        t0 = time.perf_counter()
        try:
            resp = self._trade_session.post(TRADE_URL, data=payload, timeout=20)
            dur = (time.perf_counter() - t0) * 1000
            print(f"  ⏱️ [LATENCY] POST completed in {dur:.1f}ms", flush=True)
            return resp.json()
        except Exception as exc:
            dur = (time.perf_counter() - t0) * 1000
            print(f"  ⏱️ [LATENCY] POST failed after {dur:.1f}ms: {exc}", flush=True)
            return {"error": str(exc)}

    def _prewarm_connection(self):
        """Fire background HEAD to keep PumpPortal connection alive."""
        if not self.state.try_claim_prewarm(4.0):
            return
        def _warm():
            try:
                self._trade_session.head("https://pumpportal.fun/api/trade", timeout=3)
                self.state.set_prewarm_throttle(60.0)
                audit_log("PREWARM", "", "", "CONNECTION_WARMED", "pre-warmed PumpPortal socket")
                print(f"  🔥 [PRE-WARM] Socket pre-warmed!", flush=True)
            except Exception:
                self.state.set_prewarm_throttle(4.0)
        threading.Thread(target=_warm, daemon=True).start()

    @staticmethod
    def _fee_fields(settings: dict) -> dict:
        if settings.get("jito_tip_sol", 0) > 0:
            return {"jitoTipSol": settings["jito_tip_sol"]}
        return {"priorityFee": settings.get("priority_fee_sol", 0.00001)}

    @staticmethod
    def _get_api_error(result: dict) -> str:
        err = result.get("error")
        if err:
            return str(err)
        errs = result.get("errors")
        if errs:
            return "; ".join(str(e) for e in errs) if isinstance(errs, list) else str(errs)
        return "?"

    @staticmethod
    def _extract_program_error(err) -> int | None:
        if not isinstance(err, dict):
            return None
        ie = err.get("InstructionError")
        if not isinstance(ie, list) or len(ie) < 2:
            return None
        detail = ie[1]
        if isinstance(detail, dict):
            return detail.get("Custom")
        return None

    @staticmethod
    def pool_for_mc(mc_usd: float) -> str:
        return "pump-amm" if mc_usd >= PUMP_AMM_THRESHOLD else "pump"

    def _log_trade(self, action: str, symbol: str, mint: str, mc_usd: float,
                   sig: str = "", extra: str = ""):
        """Write timestamped BUY/SELL to console + file."""
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        sig_part = f"  sig={sig[:20]}…" if sig else ""
        extra_part = f"  {extra}" if extra else ""
        line = f"[{ts}] [{action}]  {symbol}  MC=${mc_usd:,.0f}{sig_part}{extra_part}"
        print(f"-->> {line}", flush=True)
        self.csv.append_trade_log(line)

    def _scan_website_sync(self, mint: str, website_url: str, creator: str, symbol: str):
        """Background website scan for mint address verification. Delegates to shared module-level function."""
        scan_website_for_mint(mint, website_url, symbol, self.state)

    def _check_crash(self, mint: str, wl_entry: dict, mc: float, entry_mc: float, now: float):
        """Track tokens that spike to entry then crash → auto-blacklist."""
        if mc >= entry_mc:
            existing = self.state.get_crash_entry(mint)
            if existing is None:
                self.state.set_crash_entry(mint, {
                    "cross_time": now, "cross_mc": mc, "peak_mc": mc,
                    "creator": wl_entry.get("creator", ""),
                })
            elif mc > existing["peak_mc"]:
                self.state.update_crash_entry(mint, peak_mc=mc)

        elif mc <= CRASH_FLOOR_MC:
            ct = self.state.get_crash_entry(mint)
            if ct and (now - ct.get("cross_time", 0)) <= CRASH_WINDOW_SECONDS:
                symbol = wl_entry.get("symbol", "?")
                creator_wallet = ct.get("creator", "")
                audit_log("RUG_DETECTED", symbol, mint, "CRASH", f"${mc:,.0f} within {(now - ct['cross_time']):.1f}s peak=${ct['peak_mc']:,.0f}")
                print(f"\n  !! [RUG DETECTED] {symbol} — crashed to ${mc:,.0f} "
                      f"within {(now - ct['cross_time']):.1f}s (peak=${ct['peak_mc']:,.0f})", flush=True)

                self.state.blacklist_mint(mint)
                self.csv.append_blacklist("", "", mint, "RUG_DETECTED", symbol)
                if creator_wallet:
                    self.state.blacklist_creator(creator_wallet)
                    self.csv.append_blacklist(creator_wallet, "creator", mint, "RUG_DETECTED", symbol)
                    funder = self.state.get_funder(creator_wallet)
                    if funder:
                        self.state.blacklist_creator(funder)
                        self.csv.append_blacklist(funder, "master", mint, "RUG_DETECTED", symbol)

                self.state.pop_crash_entry(mint)
                audit_log("RUG_BLACKLISTED", symbol, mint, "WALLETS_BLACKLISTED", "creator + funder blacklisted")
                print(f"  !! [BLACKLIST ADDED] {symbol} — wallets blacklisted", flush=True)

    # ── Wallet Data ───────────────────────────────────────────────────────────
    def fetch_wallet_data(self) -> dict:
        """Get wallet balance + PnL, cached for WALLET_CACHE_TTL seconds."""
        cache, cache_at = self.state.get_wallet_cache()
        now = time.time()
        if cache and (now - cache_at) < WALLET_CACHE_TTL:
            return cache

        sol_balance = cache.get("sol_balance", 0.0) if cache else 0.0
        try:
            import requests
            http_url, _ = self.state.get_helius_urls()
            resp = self._rpc_session.post(
                http_url,
                json={"jsonrpc": "2.0", "id": 1, "method": "getBalance",
                       "params": [WALLET_PUBKEY]},
                timeout=10,
            )
            lamports = resp.json().get("result", {}).get("value", 0)
            sol_balance = lamports / 1_000_000_000
        except Exception:
            pass

        sol_price = self.state.get_sol_price()
        closed_trades = self.state.get_closed_trades()
        total_invested = sum(t.get("buy_sol", 0) for t in closed_trades)
        total_returned = 0.0
        for t in closed_trades:
            mc_buy = t.get("mc_at_buy", 1)
            mc_sell = t.get("mc_at_sell", 1)
            if mc_buy > 0:
                total_returned += t.get("buy_sol", 0) * (mc_sell / mc_buy) * 0.90

        pnl_sol = total_returned - total_invested
        result = {
            "pubkey": WALLET_PUBKEY,
            "sol_balance": round(sol_balance, 6),
            "usd_balance": round(sol_balance * sol_price, 2),
            "sol_price": round(sol_price, 2),
            "total_invested_sol": round(total_invested, 6),
            "total_returned_sol": round(total_returned, 6),
            "pnl_sol": round(pnl_sol, 6),
            "pnl_usd": round(pnl_sol * sol_price, 2),
            "open_positions": list(self.state.get_all_positions().values()),
            "closed_trades": len(closed_trades),
            "fetched_at": datetime.now(timezone.utc).isoformat(),
        }
        self.state.set_wallet_cache(result)
        return result
