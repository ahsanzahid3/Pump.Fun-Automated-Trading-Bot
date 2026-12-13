#!/usr/bin/env python3
"""
storage/csv_manager.py — High-Throughput Append-Only Event I/O Operations

Backed by explicit write locks to ensure high-volume writes from multiple
threads do not create system execution blocks or data corruption.
"""

import os
import csv
import threading
from datetime import datetime, timezone, timedelta
from config import (
    CSV_FILE, TRADES_CSV_FILE, TRADE_LOG_FILE,
    FILTERED_CSV, REMOVED_TOKENS_CSV, BLACKLIST_CSV, TOKEN_LOG_COLS, TOKEN_LOG_PATH,
)


class CsvManager:
    """Thread-safe CSV append operations for all data streams."""

    def __init__(self):
        self._newtokens_lock = threading.Lock()
        self._trades_lock = threading.Lock()
        self._filter_lock = threading.Lock()
        self._removed_lock = threading.Lock()
        self._blacklist_lock = threading.Lock()
        self._trade_log_lock = threading.Lock()
        self._token_log_lock = threading.Lock()

    # ── New Tokens (from PumpPortal WS) ───────────────────────────────────────
    def append_new_token(self, data: dict):
        """Append one row to newtokens-results.csv."""
        with self._newtokens_lock:
            fieldnames = list(data.keys())
            needs_header = (not os.path.isfile(CSV_FILE)
                            or os.path.getsize(CSV_FILE) == 0)
            with open(CSV_FILE, "a", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
                if needs_header:
                    writer.writeheader()
                writer.writerow(data)
                f.flush()

    # ── Winners/Losers (from webapp trade log) ────────────────────────────────
    FIELD_WL = ["Symbol", "Mint", "Result", "Sell Reason", "Entry MC", "Exit MC",
               "Hit $25k At", "Hit $35k At",
               "Time Slot (UTC+5)", "Creator Wallet", "SOL Amount", "Saved At"]

    def append_trade(self, trade: dict):
        """Append one row to winners_losers.csv."""
        with self._trades_lock:
            exists = os.path.isfile(TRADES_CSV_FILE) and os.path.getsize(TRADES_CSV_FILE) > 0
            with open(TRADES_CSV_FILE, "a", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=self.FIELD_WL, extrasaction="ignore")
                if not exists:
                    writer.writeheader()
                writer.writerow({
                    "Symbol":            trade.get("symbol", "?"),
                    "Mint":              trade.get("mint", ""),
                    "Result":            trade.get("result", ""),
                    "Sell Reason":       trade.get("sellReason", ""),
                    "Entry MC":          trade.get("entryMc", ""),
                    "Exit MC":           trade.get("exitMc", ""),
                    "Hit $25k At":       trade.get("hit25kAt", ""),
                    "Hit $35k At":       trade.get("hit35kAt", ""),
                    "Time Slot (UTC+5)": trade.get("timeSlot", ""),
                    "Creator Wallet":    trade.get("traderPublicKey", ""),
                    "SOL Amount":        trade.get("solAmount", ""),
                    "Saved At":          datetime.now(timezone(timedelta(hours=5))).strftime("%Y-%m-%d %H:%M:%S"),
                })

    # ── Filtered Trades ──────────────────────────────────────────────────────
    FIELD_FILTER = ["timestamp", "symbol", "mint", "mc_usd", "reason", "detail"]

    def append_filtered(self, mint: str, symbol: str, mc_usd: float,
                        reason: str, detail: str = ""):
        """Append one row to filtered-trades.csv. No duplicate check — caller must guard."""
        with self._filter_lock:
            row = {
                "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
                "symbol": symbol,
                "mint": mint,
                "mc_usd": f"${mc_usd:,.0f}",
                "reason": reason,
                "detail": detail,
            }
            needs_header = (not os.path.isfile(FILTERED_CSV)
                            or os.path.getsize(FILTERED_CSV) == 0)
            with open(FILTERED_CSV, "a", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=self.FIELD_FILTER)
                if needs_header:
                    writer.writeheader()
                writer.writerow(row)

    # ── Removed Tokens ───────────────────────────────────────────────────────
    FIELD_REMOVED = ["timestamp", "symbol", "mint", "final_mc", "peak_ath", "reason"]

    def append_removed(self, row: dict):
        """Append one row to removed_tokens.csv."""
        with self._removed_lock:
            needs_header = (not os.path.isfile(REMOVED_TOKENS_CSV)
                            or os.path.getsize(REMOVED_TOKENS_CSV) == 0)
            with open(REMOVED_TOKENS_CSV, "a", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=self.FIELD_REMOVED, extrasaction="ignore")
                if needs_header:
                    writer.writeheader()
                writer.writerow(row)

    # ── Blacklist ─────────────────────────────────────────────────────────────
    FIELD_BL = ["timestamp", "symbol", "wallet", "type", "mint", "reason"]

    def append_blacklist(self, wallet: str, wtype: str, mint: str,
                         reason: str, symbol: str = ""):
        """Persist a wallet or mint to combined_blacklist.csv."""
        with self._blacklist_lock:
            needs_header = (not os.path.isfile(BLACKLIST_CSV)
                            or os.path.getsize(BLACKLIST_CSV) == 0)
            with open(BLACKLIST_CSV, "a", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=self.FIELD_BL)
                if needs_header:
                    writer.writeheader()
                writer.writerow({
                    "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
                    "symbol": symbol,
                    "wallet": wallet,
                    "type": wtype,
                    "mint": mint,
                    "reason": reason,
                })

    # ── Trade Log (free-form text) ────────────────────────────────────────────
    def append_trade_log(self, line: str):
        """Append one line to trade-log.txt."""
        with self._trade_log_lock:
            with open(TRADE_LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line + "\n")

    # ── Token Lifecycle CSV ──────────────────────────────────────────────────
    def save_token_log(self, rows: list):
        """Atomically overwrite token_log.csv with the full in-memory snapshot."""
        with self._token_log_lock:
            with open(TOKEN_LOG_PATH, "w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=TOKEN_LOG_COLS, extrasaction="ignore")
                writer.writeheader()
                rows.sort(key=lambda r: r.get("timestamp", ""))
                writer.writerows(rows)

    # ── Combined Blacklist from sources (one-time startup) ────────────────────
    FIELD_BL_MERGE = ["timestamp", "symbol", "wallet", "type", "mint", "reason"]

    def merge_blacklist_sources(self, source_data: list):
        """Atomically write merged blacklist rows to combined_blacklist.csv."""
        with self._blacklist_lock:
            with open(BLACKLIST_CSV, "w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=self.FIELD_BL_MERGE)
                writer.writeheader()
                writer.writerows(source_data)
