#!/usr/bin/env python3
"""
core/audit_logger.py — Non-blocking queue-based audit CSV writer.

Every terminal log entry (FILTER, WATCH, MIGRATED, BUY, SELL, etc.) is
pushed to a thread-safe queue. A single background daemon thread drains
the queue and appends to audit_log.csv — zero blocking on the main threads.

CSV columns: timestamp_utc, tag, symbol, mint, reason, detail
"""

import csv
import os
import queue
import threading
import time
from datetime import datetime, timezone

from config import DATA_DIR


AUDIT_CSV = os.path.join(DATA_DIR, "audit_log.csv")
AUDIT_COLS = ["timestamp_utc", "tag", "symbol", "mint", "reason", "detail"]


class AuditLogger:
    """
    Singleton audit logger. Thread-safe, non-blocking.

    Usage:
        from core.audit_logger import audit_log
        audit_log("FILTER", symbol, mint, "NON_IPFS_URI", uri[:80])
    """

    _instance = None
    _lock = threading.Lock()

    def __init__(self):
        self._q = queue.Queue(maxsize=20000)
        self._writer_thread = threading.Thread(target=self._writer_loop, daemon=True)
        self._writer_thread.start()
        # Write header on init
        self._write_header()

    def _write_header(self):
        try:
            needs_header = not os.path.isfile(AUDIT_CSV) or os.path.getsize(AUDIT_CSV) == 0
            if needs_header:
                with open(AUDIT_CSV, "w", newline="", encoding="utf-8") as f:
                    writer = csv.DictWriter(f, fieldnames=AUDIT_COLS)
                    writer.writeheader()
        except Exception:
            pass

    def _writer_loop(self):
        """Drain queue and batch-write to CSV every 0.5s or 50 rows."""
        batch = []
        last_flush = time.time()
        while True:
            try:
                row = self._q.get(timeout=0.5)
                batch.append(row)
            except queue.Empty:
                pass

            now = time.time()
            if batch and (len(batch) >= 50 or now - last_flush >= 2.0):
                self._flush_batch(batch)
                batch.clear()
                last_flush = now

    def _flush_batch(self, rows: list):
        """Append a batch of rows to CSV under a write lock."""
        try:
            with open(AUDIT_CSV, "a", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=AUDIT_COLS)
                writer.writerows(rows)
                f.flush()
            os.fsync(f.fileno())
        except Exception:
            pass

    def log(self, tag: str, symbol: str, mint: str, reason: str = "",
            detail: str = ""):
        """
        Enqueue one audit entry. Never blocks the caller.

        Args:
            tag:     Log tag e.g. "FILTER", "WATCH", "MIGRATED", "BUY", "SELL"
            symbol:  Token symbol (may be "?" if unknown)
            mint:    Token mint address (empty string if unknown)
            reason:  Short reason code e.g. "NON_IPFS_URI", "MAYHEM_MODE"
            detail:  Human-readable detail
        """
        try:
            self._q.put_nowait({
                "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                "tag": tag,
                "symbol": symbol[:20] if symbol else "?",
                "mint": mint,
                "reason": (reason or "")[:60],
                "detail": (detail or "")[:200],
            })
        except queue.Full:
            pass  # drop on overflow — never block the caller


# ── Global singleton ─────────────────────────────────────────────────────────
_audit_logger = None

def get_audit_logger() -> AuditLogger:
    global _audit_logger
    if _audit_logger is None:
        with AuditLogger._lock:
            if _audit_logger is None:
                _audit_logger = AuditLogger()
    return _audit_logger

# Convenience function
def audit_log(tag: str, symbol: str, mint: str, reason: str = "", detail: str = ""):
    get_audit_logger().log(tag, symbol, mint, reason, detail)
