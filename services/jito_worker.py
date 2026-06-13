#!/usr/bin/env python3
"""
services/jito_worker.py — Jito Bundle Detection Watcher

Monitors every token that enters the watchlist for Jito MEV wallet
participation in its creation transaction. Uses a persistent monitoring
dict with a 5-second initial delay followed by up to 15 seconds of
retrying (every ~3s) to wait for Helius RPC to index the creation tx.

Key design:
  - NO_SIGNATURES is NOT treated as "clean" — it means "keep trying."
  - Only two definitive outcomes: CLEAN (sigs found, no Jito wallets)
    or JITO_DETECTED (Jito wallets present).
  - After 20s total from watchlist entry, the token is marked as
    TIMEOUT (treated as "allowed to buy but uncertain") and removed
    from the monitor.

Non-blocking: runs in its own daemon thread on a 1s tick loop. Does
not queue or block any other filter.

Architecture:
            [WATCH] token added
                   │
                   ▼
          JitoPrefilter.monitor_token(mint, symbol)
                   │
                   ▼ (daemon thread, 1s tick loop)
          ┌──────────────────────────────────────────┐
          │  elapsed < 5s  → skip                    │
          │  5s ≤ elapsed < 20s → check every ~3s    │
          │  elapsed ≥ 20s → TIMEOUT, remove          │
          └──────────────────────────────────────────┘
                   │
        ┌──────────┴──────────┐
        ▼                     ▼
   NO_SIGNATURES          SIGNATURES FOUND
   (keep trying)               │
                          ┌────┴────┐
                          ▼         ▼
                     jito_clean   jito_detected
                     (allow buy)  → remove from WATCH
                                  → if bought: emergency sell
"""

import json
import threading
import time
import urllib.request

from config import BROWSER_HEADERS
from core.audit_logger import audit_log

# Known Jito MEV / sandwich wallet addresses (from Jito-Bundle-Detection.py)
JITO_WALLETS = frozenset({
    "96gYZGLnJYVFmbjzopPSU6QiEV5fGqZNyN9nmNhvrZU5",
    "HFqU5x63VTqvQss8hp11i4wVV8bD44PvwucfZ2bU7gRe",
    "Cw8CFyM9FkoMi7K7Crf6HNQqf4uEMzpKw6QNghXLvLkY",
    "ADaUMid9yfUytqMBgopwjb2DTLSokTSzL1zt6iGPaS49",
    "DfXygSm4jCyNCybVYYK6DwvWqjKee8pbDmJGcLWNDXjh",
    "ADuUkR4vqLUMWXxW9gh6D6L8pMSawimctcNZ5pGwDcEt",
    "DttWaMuVvTiduZRnguLF7jNxTgiMBZ1hyAumKUiL2KRL",
    "3AVi9Tg9Uo68tJfuvoKvqKNWKkC5wPdSSdeBnizKZ6jT",
})

# Timing constants (seconds)
WAIT_BEFORE_FIRST_CHECK = 5      # wait after watchlist entry before first check
RETRY_INTERVAL = 3               # time between checks
MAX_VERIFICATION_WINDOW = 20     # total window from watchlist entry
# Verification attempts ≈ (20 - 5) / 3 ≈ 5 checks total


class JitoPrefilter:
    """
    Background daemon thread that persistently monitors watchlist tokens
    for Jito MEV wallet participation in their creation transactions.

    Created and started inside ExecutionEngine.__init__().
    Accessed by MetadataWorker through state.jito_prefilter.
    """

    def __init__(self, state):
        self.state = state
        self._monitor = {}       # mint -> {symbol, first_seen, last_check_at}
        self._monitor_lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, daemon=True, name="jito-prefilter")
        self._running = False

    @property
    def _http_url(self):
        """Get the current Helius HTTP URL from state (rotates on 429)."""
        http_url, _ = self.state.get_helius_urls()
        return http_url

    def start(self):
        """Start the daemon worker thread."""
        self._running = True
        self._thread.start()
        print("  [JITO PREFILTER] Started (monitoring mode — 5s wait + 15s verify)", flush=True)

    def stop(self):
        """Signal the worker to stop."""
        self._running = False

    def monitor_token(self, mint: str, symbol: str):
        """
        Register a token for Jito bundle monitoring.

        Called by MetadataWorker._add_to_watchlist() when a token enters
        WATCH. The worker waits 5s, then retries every 3s for 15s until
        it gets a definitive CLEAN or JITO_DETECTED result, or the 20s
        window expires (TIMEOUT).

        Thread-safe. No-op if already registered or already resolved.
        """
        if self.state.is_jito_clean(mint) or self.state.is_jito_detected(mint):
            return
        with self._monitor_lock:
            if mint in self._monitor:
                return
            self._monitor[mint] = {
                "symbol": symbol,
                "first_seen": time.time(),
                "last_check_at": 0,
            }

    def _remove_from_monitor(self, mint: str):
        """Remove a token from the monitor dict (thread-safe)."""
        with self._monitor_lock:
            self._monitor.pop(mint, None)

    # ── Main Loop ─────────────────────────────────────────────────────────

    def _run(self):
        """Main tick loop — runs in daemon thread, checks every 1s."""
        while self._running:
            time.sleep(1.0)
            now = time.time()

            # Snapshot current mints under lock
            with self._monitor_lock:
                mints = list(self._monitor.keys())

            for mint in mints:
                # Double-check under lock
                with self._monitor_lock:
                    entry = self._monitor.get(mint)
                    if not entry:
                        continue
                    first_seen = entry["first_seen"]
                    last_check = entry["last_check_at"]
                    symbol = entry["symbol"]

                elapsed = now - first_seen

                # ── Phase 1: Initial wait ──────────────────────────────────
                if elapsed < WAIT_BEFORE_FIRST_CHECK:
                    continue

                # ── Phase 2: Verification window (5s – 20s) ────────────────
                if elapsed < MAX_VERIFICATION_WINDOW:
                    # Rate-limit: check every RETRY_INTERVAL seconds
                    if (now - last_check) < RETRY_INTERVAL:
                        continue

                    # Update last_check_at under lock
                    with self._monitor_lock:
                        if mint in self._monitor:
                            self._monitor[mint]["last_check_at"] = now

                    # Do the actual check
                    resolved = self._run_check(mint, symbol)
                    if resolved:
                        self._remove_from_monitor(mint)
                    continue

                # ── Phase 3: Timeout (≥ 20s with no definitive result) ────
                self._handle_timeout(mint, symbol)
                self._remove_from_monitor(mint)

    def _run_check(self, mint: str, symbol: str) -> bool:
        """
        Perform one Jito check attempt.

        Returns True if resolved (CLEAN or JITO_DETECTED), False if
        NO_SIGNATURES (should retry later).
        """
        # ── 1. Fetch signatures for this mint ─────────────────────────────
        sigs = self._fetch_signatures(mint)

        if not sigs:
            # NO_SIGNATURES — Helius hasn't indexed yet. Keep trying.
            return False

        # Last signature is the earliest (creation) transaction
        creation_sig = sigs[-1]

        # ── 2. Fetch the creation transaction ────────────────────────────
        tx = self._fetch_tx(creation_sig)
        if tx is None:
            # Tx not available yet; we'll retry next cycle
            return False

        # ── 3. Extract addresses and cross-reference ──────────────────────
        all_addresses = self._extract_addresses(tx)
        found = sorted(w for w in JITO_WALLETS if w in all_addresses)

        # ── 4. Report result ──────────────────────────────────────────────
        if found:
            wallet_str = ", ".join(w[:12] + ".." for w in found[:3])
            print(f"\n  !! [JITO BUNDLE] {symbol} — Jito wallets in creation tx: {wallet_str}",
                  flush=True)

            self.state.mark_jito_detected(mint, found)

            # If already bought → emergency sell handled by exec engine tick
            # If not bought → remove from watchlist immediately
            if not self.state.has_position(mint):
                self.state.pop_watchlist(mint)
                print(f"  !! [JITO BUNDLE] Removing {symbol} from watchlist...", flush=True)
                self.state.log_token_event(mint, symbol, "", "FILTERED",
                                           status="WATCHLIST_FILTER", reason="JITO_BUNDLE",
                                           detail=f"Jito wallets in creation tx: {wallet_str}")
            else:
                print(f"  !! [JITO BUNDLE] {symbol} already bought — emergency sell queued...", flush=True)
                self.state.log_token_event(mint, symbol, "", "JITO_DETECTED",
                                           status="EMERGENCY_SELL_PENDING",
                                           reason="JITO_BUNDLE_POST_BUY",
                                           detail=f"Jito wallets found after buy: {wallet_str}")
        else:
            self.state.mark_jito_clean(mint)
            audit_log("JITO", symbol, mint, "CLEAN",
                      f"verified — {len(all_addresses)} addresses checked, 0 Jito wallets")
            print(f"  [JITO] {symbol} — ✅ CLEAN (no Jito wallets in creation tx)", flush=True)

        return True  # resolved

    def _handle_timeout(self, mint: str, symbol: str):
        """
        Called when the 20s verification window expires without a definitive
        CLEAN or JITO_DETECTED result. Marks the token as "jito_timeout"
        so the buy is allowed to proceed, but the token is NOT marked clean —
        enabling the post-buy safety net to still catch Jito if detected later.
        """
        self.state.mark_jito_timeout(mint)
        audit_log("JITO", symbol, mint, "TIMEOUT",
                  "no definitive result within 20s — allowed to buy but uncertain")
        print(f"  [JITO] {symbol} — ⏱️ TIMEOUT (20s expired, NO_SIGNATURES — allowing buy)", flush=True)

    # ── Helius RPC helpers ─────────────────────────────────────────────────

    def _fetch_signatures(self, mint: str) -> list:
        """
        Fetch transaction signatures for the given mint using
        getSignaturesForAddress. Returns list (oldest last) or empty list.
        """
        payload = json.dumps({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "getSignaturesForAddress",
            "params": [mint, {"limit": 10}],
        }).encode("utf-8")

        try:
            req = urllib.request.Request(
                self._http_url,
                data=payload,
                headers={"Content-Type": "application/json", **BROWSER_HEADERS},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read())
            if "error" in data:
                return []
            return [s["signature"] for s in (data.get("result") or [])]
        except Exception:
            return []

    def _fetch_tx(self, signature: str) -> dict | None:
        """Fetch full transaction data from Helius RPC, return parsed result or None."""
        payload = json.dumps({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "getTransaction",
            "params": [
                signature,
                {
                    "encoding": "jsonParsed",
                    "maxSupportedTransactionVersion": 0,
                },
            ],
        }).encode("utf-8")

        try:
            req = urllib.request.Request(
                self._http_url,
                data=payload,
                headers={"Content-Type": "application/json", **BROWSER_HEADERS},
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read())
            if "error" in data:
                return None
            return data.get("result")
        except Exception:
            return None

    @staticmethod
    def _extract_addresses(tx: dict) -> set:
        """Extract every on-chain address from a parsed Solana transaction.
        Mirrors the logic from Jito-Bundle-Detection.py."""
        addresses = set()

        # Account keys (top-level)
        account_keys = (
            tx.get("transaction", {})
              .get("message", {})
              .get("accountKeys", [])
        )
        for key in account_keys:
            if isinstance(key, dict):
                pk = key.get("pubkey")
                if pk:
                    addresses.add(pk)
            elif isinstance(key, str):
                addresses.add(key)

        # Instructions (parsed)
        instructions = (
            tx.get("transaction", {})
              .get("message", {})
              .get("instructions", [])
        )
        for ins in instructions:
            parsed = ins.get("parsed")
            if isinstance(parsed, dict):
                info = parsed.get("info", {})
                for value in info.values():
                    if isinstance(value, str) and len(value) >= 32:
                        addresses.add(value)

        # Inner instructions
        meta = tx.get("meta") or {}
        for inner in (meta.get("innerInstructions") or []):
            for inner_ins in (inner.get("instructions") or []):
                parsed = inner_ins.get("parsed")
                if isinstance(parsed, dict):
                    info = parsed.get("info", {})
                    for value in info.values():
                        if isinstance(value, str) and len(value) >= 32:
                            addresses.add(value)

        # Loaded addresses (ALT)
        loaded = meta.get("loadedAddresses") or {}
        for key_list in (loaded.get("writable") or []):
            if isinstance(key_list, dict):
                pk = key_list.get("pubkey")
                if pk:
                    addresses.add(pk)
        for key_list in (loaded.get("readonly") or []):
            if isinstance(key_list, dict):
                pk = key_list.get("pubkey")
                if pk:
                    addresses.add(pk)

        return addresses
