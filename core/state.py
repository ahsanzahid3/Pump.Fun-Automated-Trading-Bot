#!/usr/bin/env python3
"""
core/state.py — Thread-Safe Shared In-Memory Data Store & State Engine

Central synchronization engine using structural primitive locks
(threading.Lock) to eliminate resource contention among concurrent threads.
All modules read/write state through this class.
"""

import threading
import time
import collections
from datetime import datetime, timezone


class StateEngine:
    """Thread-safe central state container for the entire application."""

    def __init__(self):
        # ── Mode ─────────────────────────────────────────────────────────────
        self._mode_lock = threading.Lock()
        self.current_mode = "monitor"  # "monitor" | "execute"

        # ── Open Positions ───────────────────────────────────────────────────
        self._positions_lock = threading.Lock()
        self.open_positions = {}   # mint -> position dict
        self.closed_trades = []    # list of completed trade dicts

        # ── Trade Settings ───────────────────────────────────────────────────
        self._settings_lock = threading.Lock()
        self.trade_settings = {
            "jito_tip_sol":        0.00001,
            "priority_fee_sol":    0.0,
            "entry_mc_usd":        25000,
            "target_mc_usd":       0,
            "target_profit_pct":   0,
            "stop_loss_pct":       30,
            "trail_after_tp_pct":  0,
            "social_requirement":  "any",
            "sell_parallel":       3,
            "buy_delay_seconds":   0,
            "buy_amount_sol":      0.007,
        }

        # ── Token Price Cache ────────────────────────────────────────────────
        self._prices_lock = threading.Lock()
        self.token_prices = {}      # mint -> {"usd_market_cap", "ath_usd_market_cap", "last_updated"}
        self.token_creators = {}    # mint -> creator_wallet
        self.sol_price_usd = 86.0   # updated on startup + live

        # ── Mints to Subscribe (HTTP proxy requests) ─────────────────────────
        self._subscribe_lock = threading.Lock()
        self.mints_to_subscribe = set()

        # ── Backend Watchlist ────────────────────────────────────────────────
        self._watchlist_lock = threading.Lock()
        self.backend_watchlist = {}   # mint -> {symbol, buy_pending, created_at, creator, ...}

        # ── Pending Metadata Queue ───────────────────────────────────────────
        self._metadata_lock = threading.Lock()
        self.pending_metadata = collections.deque(maxlen=2000)

        # ── Filter / Blacklist State ─────────────────────────────────────────
        self._filter_log_lock = threading.Lock()
        self.filter_logged = set()        # mints already written to filtered-trades.csv
        self._creation_filtered_lock = threading.Lock()
        self.creation_filtered = {}       # mint -> {symbol, reason, detail}

        self._blacklist_lock = threading.Lock()
        self.blacklisted_creators = set()
        self.blacklisted_mints = set()

        self._crash_tracker_lock = threading.Lock()
        self.crash_tracker = {}           # mint -> {cross_time, cross_mc, peak_mc, creator}

        # ── Bundle Detection ─────────────────────────────────────────────────
        self._bundle_trades_lock = threading.Lock()
        self.bundle_trades = {}           # mint -> [{timestamp, solAmount, type}, ...]
        self._bundle_flagged_lock = threading.Lock()
        self.bundle_flagged = set()       # mints already flagged

        # ── Jito Prefilter (pre-buy) ────────────────────────────────────────────
        self._jito_lock = threading.Lock()
        self.jito_prefilter_clean = set()      # mints that passed Jito check (verified clean)
        self.jito_prefilter_detected = {}       # mint -> {wallets: list}
        self.jito_prefilter_queued = set()      # mints already queued for check
        self.jito_prefilter_timeout = set()     # mints that expired 20s window without definitive result

        # ── Removed Tokens ───────────────────────────────────────────────────
        self._removed_lock = threading.Lock()
        self.removed_tokens = collections.deque(maxlen=5000)

        # ── Monitor Mode "Seen" Set ──────────────────────────────────────────
        self._monitor_seen_lock = threading.Lock()
        self.monitor_mode_seen = set()

        # ── Social URL Dedup ─────────────────────────────────────────────────
        self._socials_lock = threading.Lock()
        self.seen_websites = set()
        self.seen_twitters = set()

        # ── Master Wallet Filter ─────────────────────────────────────────────
        self._funder_lock = threading.Lock()
        self.creator_funder_cache = {}     # wallet -> funder wallet
        self.master_wallet_set = set()     # known master wallets
        self._helius_funder_lock = threading.Lock()
        self.helius_funder_cache = {}      # wallet -> funder (live on first sighting)

        # ── Helius Key Rotation ──────────────────────────────────────────────
        self._helius_key_lock = threading.Lock()
        self.helius_keys = []
        self.helius_key_idx = 0
        self.solana_http = "https://mainnet.helius-rpc.com/?api-key=90eeb101-18fc-4c83-a7ad-bfd05c471bc8"
        self.solana_wss = "wss://mainnet.helius-rpc.com/?api-key=90eeb101-18fc-4c83-a7ad-bfd05c471bc8"

        # ── Wallet Cache ─────────────────────────────────────────────────────
        self._wallet_cache_lock = threading.Lock()
        self.wallet_cache = None
        self.wallet_cache_at = 0.0

        # ── TX Pending Signatures ────────────────────────────────────────────
        self._pending_sigs_lock = threading.Lock()
        self.pending_sigs = {}   # signature -> {symbol, trade_type, mint, pos_backup, registered_at}

        # ── Failed Buy Mints ─────────────────────────────────────────────────
        self._failed_buy_lock = threading.Lock()
        self.failed_buy_mints = set()

        # ── Token Lifecycle ──────────────────────────────────────────────────
        self._lifecycle_lock = threading.Lock()
        self.token_lifecycle = {}    # mint -> full lifecycle dict
        self.token_lifecycle_dirty = False

        # ── Pre-warm state ───────────────────────────────────────────────────
        self._prewarm_lock = threading.Lock()
        self.last_prewarm_time = 0.0
        self.prewarm_throttle = 4.0

        # ── Trade log lock ───────────────────────────────────────────────────
        self._trade_log_lock = threading.Lock()

        # ── Jito Prefilter ────────────────────────────────────────────────────
    def mark_jito_queued(self, mint: str):
        with self._jito_lock:
            self.jito_prefilter_queued.add(mint)

    def was_jito_queued(self, mint: str) -> bool:
        with self._jito_lock:
            return mint in self.jito_prefilter_queued

    def mark_jito_clean(self, mint: str):
        with self._jito_lock:
            self.jito_prefilter_clean.add(mint)
            self.jito_prefilter_queued.discard(mint)
            self.jito_prefilter_timeout.discard(mint)

    def is_jito_clean(self, mint: str) -> bool:
        with self._jito_lock:
            return mint in self.jito_prefilter_clean

    def mark_jito_detected(self, mint: str, wallets: list):
        with self._jito_lock:
            self.jito_prefilter_detected[mint] = {"wallets": wallets}
            self.jito_prefilter_queued.discard(mint)
            self.jito_prefilter_timeout.discard(mint)

    def is_jito_detected(self, mint: str) -> bool:
        with self._jito_lock:
            return mint in self.jito_prefilter_detected

    def get_jito_filtered_mints(self) -> set:
        with self._jito_lock:
            return set(self.jito_prefilter_detected.keys())

    def mark_jito_timeout(self, mint: str):
        with self._jito_lock:
            self.jito_prefilter_timeout.add(mint)
            self.jito_prefilter_queued.discard(mint)

    def is_jito_timeout(self, mint: str) -> bool:
        with self._jito_lock:
            return mint in self.jito_prefilter_timeout

    def is_jito_uncertain(self, mint: str) -> bool:
        """True if still being checked or timed out without definitive result."""
        with self._jito_lock:
            return (mint in self.jito_prefilter_queued) or (mint in self.jito_prefilter_timeout)

    # ── Mode ──────────────────────────────────────────────────────────────────
    def get_mode(self):
        with self._mode_lock:
            return self.current_mode

    def set_mode(self, mode: str):
        with self._mode_lock:
            self.current_mode = mode

    # ── Positions ─────────────────────────────────────────────────────────────
    def get_position(self, mint: str):
        with self._positions_lock:
            return self.open_positions.get(mint)

    def get_all_positions(self):
        with self._positions_lock:
            return dict(self.open_positions)

    def get_position_mints(self):
        with self._positions_lock:
            return set(self.open_positions.keys())

    def has_position(self, mint: str) -> bool:
        with self._positions_lock:
            return mint in self.open_positions

    def set_position(self, mint: str, pos: dict):
        with self._positions_lock:
            self.open_positions[mint] = pos

    def pop_position(self, mint: str):
        with self._positions_lock:
            return self.open_positions.pop(mint, None)

    def update_position(self, mint: str, **kwargs):
        with self._positions_lock:
            pos = self.open_positions.get(mint)
            if pos:
                pos.update(kwargs)

    def append_closed_trade(self, trade: dict):
        with self._positions_lock:
            self.closed_trades.append(trade)

    def get_closed_trades(self):
        with self._positions_lock:
            return list(self.closed_trades)

    # ── Trade Settings ────────────────────────────────────────────────────────
    def get_settings(self):
        with self._settings_lock:
            return dict(self.trade_settings)

    def get_setting(self, key):
        with self._settings_lock:
            return self.trade_settings.get(key)

    def update_settings(self, updates: dict):
        with self._settings_lock:
            for k, v in updates.items():
                if k in self.trade_settings and v is not None:
                    existing = self.trade_settings[k]
                    if isinstance(existing, str):
                        self.trade_settings[k] = str(v)
                    else:
                        try:
                            if isinstance(existing, float):
                                self.trade_settings[k] = float(v)
                            else:
                                self.trade_settings[k] = int(float(v))
                        except (TypeError, ValueError):
                            continue

    # ── Price Cache ───────────────────────────────────────────────────────────
    def update_price(self, mint: str, mc: float, ath: float = None):
        with self._prices_lock:
            now = time.time()
            entry = self.token_prices.get(mint)
            if entry is None:
                self.token_prices[mint] = {
                    "usd_market_cap": mc,
                    "ath_usd_market_cap": ath if ath is not None else mc,
                    "last_updated": now,
                }
            else:
                entry["usd_market_cap"] = mc
                entry["last_updated"] = now
                entry["ath_usd_market_cap"] = max(
                    entry["ath_usd_market_cap"],
                    ath if ath is not None else mc,
                )

    def get_price(self, mint: str):
        with self._prices_lock:
            return self.token_prices.get(mint)

    def set_creator(self, mint: str, creator: str):
        with self._prices_lock:
            self.token_creators[mint] = creator

    def get_creator(self, mint: str):
        with self._prices_lock:
            return self.token_creators.get(mint)

    def set_sol_price(self, price: float):
        with self._prices_lock:
            self.sol_price_usd = price

    def get_sol_price(self):
        with self._prices_lock:
            return self.sol_price_usd

    # ── Subscribe Queue ───────────────────────────────────────────────────────
    def pop_mints_to_subscribe(self):
        with self._subscribe_lock:
            mints = set(self.mints_to_subscribe)
            self.mints_to_subscribe.clear()
            return mints

    def add_mint_to_subscribe(self, mint: str):
        with self._subscribe_lock:
            self.mints_to_subscribe.add(mint)

    # ── Watchlist ─────────────────────────────────────────────────────────────
    def get_watchlist(self):
        with self._watchlist_lock:
            return dict(self.backend_watchlist)

    def get_watchlist_items(self):
        with self._watchlist_lock:
            return list(self.backend_watchlist.items())

    def get_watchlist_entry(self, mint: str):
        with self._watchlist_lock:
            return self.backend_watchlist.get(mint)

    def set_watchlist_entry(self, mint: str, entry: dict):
        with self._watchlist_lock:
            self.backend_watchlist[mint] = entry

    def pop_watchlist(self, mint: str):
        with self._watchlist_lock:
            return self.backend_watchlist.pop(mint, None)

    def update_watchlist(self, mint: str, **kwargs):
        with self._watchlist_lock:
            entry = self.backend_watchlist.get(mint)
            if entry:
                entry.update(kwargs)

    def flush_watchlist(self):
        with self._watchlist_lock:
            self.backend_watchlist.clear()

    # ── Metadata Queue ────────────────────────────────────────────────────────
    def pop_metadata_item(self):
        with self._metadata_lock:
            if self.pending_metadata:
                return self.pending_metadata.popleft()
            return None

    def append_metadata(self, item: dict):
        with self._metadata_lock:
            self.pending_metadata.append(item)

    # ── Filter Log ────────────────────────────────────────────────────────────
    def was_filter_logged(self, mint: str) -> bool:
        with self._filter_log_lock:
            return mint in self.filter_logged

    def mark_filter_logged(self, mint: str):
        with self._filter_log_lock:
            self.filter_logged.add(mint)

    # ── Creation Filtered ─────────────────────────────────────────────────────
    def get_creation_filtered(self, mint: str):
        with self._creation_filtered_lock:
            return self.creation_filtered.get(mint)

    def set_creation_filtered(self, mint: str, entry: dict):
        with self._creation_filtered_lock:
            self.creation_filtered[mint] = entry

    # ── Blacklist ─────────────────────────────────────────────────────────────
    def is_creator_blacklisted(self, creator: str) -> bool:
        with self._blacklist_lock:
            return creator in self.blacklisted_creators

    def is_mint_blacklisted(self, mint: str) -> bool:
        with self._blacklist_lock:
            return mint in self.blacklisted_mints

    def blacklist_creator(self, creator: str):
        with self._blacklist_lock:
            self.blacklisted_creators.add(creator)

    def blacklist_mint(self, mint: str):
        with self._blacklist_lock:
            self.blacklisted_mints.add(mint)

    def add_blacklisted_creators(self, creators: set):
        with self._blacklist_lock:
            self.blacklisted_creators.update(creators)

    def add_blacklisted_mints(self, mints: set):
        with self._blacklist_lock:
            self.blacklisted_mints.update(mints)

    def get_blacklisted_creators_count(self):
        with self._blacklist_lock:
            return len(self.blacklisted_creators)

    # ── Crash Tracker ─────────────────────────────────────────────────────────
    def get_crash_entry(self, mint: str):
        with self._crash_tracker_lock:
            return self.crash_tracker.get(mint)

    def set_crash_entry(self, mint: str, entry: dict):
        with self._crash_tracker_lock:
            self.crash_tracker[mint] = entry

    def update_crash_entry(self, mint: str, **kwargs):
        with self._crash_tracker_lock:
            entry = self.crash_tracker.get(mint)
            if entry:
                entry.update(kwargs)

    def pop_crash_entry(self, mint: str):
        with self._crash_tracker_lock:
            return self.crash_tracker.pop(mint, None)

    # ── Bundle Detection ──────────────────────────────────────────────────────
    def add_bundle_trade(self, mint: str, trade: dict):
        with self._bundle_trades_lock:
            old = self.bundle_trades.get(mint, [])
            now = time.time()
            old = [t for t in old if now - t["ts"] < 10.0]
            old.append(trade)
            self.bundle_trades[mint] = old
            return old

    def is_bundle_flagged(self, mint: str) -> bool:
        with self._bundle_flagged_lock:
            return mint in self.bundle_flagged

    def flag_bundle(self, mint: str):
        with self._bundle_flagged_lock:
            self.bundle_flagged.add(mint)

    # ── Removed Tokens ────────────────────────────────────────────────────────
    def append_removed_token(self, row: dict):
        with self._removed_lock:
            self.removed_tokens.append(row)

    def get_removed_tokens(self):
        with self._removed_lock:
            return list(self.removed_tokens)

    # ── Monitor Mode Seen ─────────────────────────────────────────────────────
    def is_monitor_seen(self, mint: str) -> bool:
        with self._monitor_seen_lock:
            return mint in self.monitor_mode_seen

    def add_monitor_seen(self, mint: str):
        with self._monitor_seen_lock:
            self.monitor_mode_seen.add(mint)

    def discard_monitor_seen(self, mint: str):
        with self._monitor_seen_lock:
            self.monitor_mode_seen.discard(mint)

    # ── Social URLs ───────────────────────────────────────────────────────────
    def get_seen_socials(self):
        with self._socials_lock:
            return set(self.seen_websites), set(self.seen_twitters)

    def add_seen_website(self, url: str):
        with self._socials_lock:
            self.seen_websites.add(url)

    def add_seen_twitter(self, url: str):
        with self._socials_lock:
            self.seen_twitters.add(url)

    def is_website_seen(self, url: str) -> bool:
        with self._socials_lock:
            return url in self.seen_websites

    def is_twitter_seen(self, url: str) -> bool:
        with self._socials_lock:
            return url in self.seen_twitters

    def load_seen_socials_data(self, websites: set, twitters: set):
        with self._socials_lock:
            self.seen_websites.update(websites)
            self.seen_twitters.update(twitters)

    # ── Master Wallet Filter ──────────────────────────────────────────────────
    def get_funder(self, creator: str):
        with self._funder_lock:
            return self.creator_funder_cache.get(creator)

    def is_master_wallet(self, wallet: str) -> bool:
        with self._funder_lock:
            return wallet in self.master_wallet_set

    def load_master_wallets(self, funder_map: dict, master_set: set):
        with self._funder_lock:
            self.creator_funder_cache = funder_map
            self.master_wallet_set = master_set

    def get_helius_funder(self, creator: str):
        with self._helius_funder_lock:
            return self.helius_funder_cache.get(creator)

    def set_helius_funder(self, creator: str, funder: str):
        with self._helius_funder_lock:
            self.helius_funder_cache[creator] = funder

    def has_helius_funder(self, creator: str) -> bool:
        with self._helius_funder_lock:
            return creator in self.helius_funder_cache

    # ── Helius Key Rotation ───────────────────────────────────────────────────
    def load_helius_keys(self, keys: list):
        with self._helius_key_lock:
            self.helius_keys = keys
            if keys:
                self.solana_http = f"https://mainnet.helius-rpc.com/?api-key={keys[0]}"
                self.solana_wss = f"wss://mainnet.helius-rpc.com/?api-key={keys[0]}"

    def rotate_helius_key(self):
        with self._helius_key_lock:
            if not self.helius_keys:
                return
            self.helius_key_idx = (self.helius_key_idx + 1) % len(self.helius_keys)
            k = self.helius_keys[self.helius_key_idx]
            self.solana_http = f"https://mainnet.helius-rpc.com/?api-key={k}"
            self.solana_wss = f"wss://mainnet.helius-rpc.com/?api-key={k}"
            return k

    def get_helius_urls(self):
        with self._helius_key_lock:
            return self.solana_http, self.solana_wss

    # ── Wallet Cache ──────────────────────────────────────────────────────────
    def get_wallet_cache(self):
        with self._wallet_cache_lock:
            return self.wallet_cache, self.wallet_cache_at

    def set_wallet_cache(self, cache: dict):
        with self._wallet_cache_lock:
            self.wallet_cache = cache
            self.wallet_cache_at = time.time()

    # ── Pending TXs ───────────────────────────────────────────────────────────
    def register_pending_tx(self, sig: str, info: dict):
        with self._pending_sigs_lock:
            self.pending_sigs[sig] = info

    def get_pending_sigs_snapshot(self):
        with self._pending_sigs_lock:
            return dict(self.pending_sigs)

    def pop_pending_sig(self, sig: str):
        with self._pending_sigs_lock:
            return self.pending_sigs.pop(sig, None)

    def get_pending_sigs_count(self):
        with self._pending_sigs_lock:
            return len(self.pending_sigs)

    def get_pending_sig(self, sig: str):
        with self._pending_sigs_lock:
            return self.pending_sigs.get(sig)

    # ── Failed Buy Mints ──────────────────────────────────────────────────────
    def is_failed_buy(self, mint: str) -> bool:
        with self._failed_buy_lock:
            return mint in self.failed_buy_mints

    def mark_failed_buy(self, mint: str):
        with self._failed_buy_lock:
            self.failed_buy_mints.add(mint)

    def clear_failed_buy(self, mint: str):
        with self._failed_buy_lock:
            self.failed_buy_mints.discard(mint)

    # ── Token Lifecycle ───────────────────────────────────────────────────────
    def log_token_event(self, mint: str, symbol: str, creator: str,
                        stage: str, status: str = "", reason: str = "",
                        detail: str = "", mc_usd: float = 0):
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._lifecycle_lock:
            existing = self.token_lifecycle.get(mint)
            if existing is None:
                self.token_lifecycle[mint] = {
                    "timestamp": now_str,
                    "mint": mint,
                    "symbol": symbol,
                    "creator": creator or "",
                    "stage": stage,
                    "status": status,
                    "reason": reason,
                    "detail": str(detail)[:200] if detail else "",
                    "mc_usd": mc_usd,
                }
            else:
                existing["stage"] = stage
                existing["status"] = status
                existing["reason"] = reason
                existing["detail"] = str(detail)[:200] if detail else ""
                existing["mc_usd"] = mc_usd
            self.token_lifecycle_dirty = True

    def get_lifecycle_snapshot(self):
        with self._lifecycle_lock:
            return list(self.token_lifecycle.values())

    def is_lifecycle_dirty(self) -> bool:
        with self._lifecycle_lock:
            return self.token_lifecycle_dirty

    def clear_lifecycle_dirty(self):
        with self._lifecycle_lock:
            self.token_lifecycle_dirty = False

    # ── Prewarm ───────────────────────────────────────────────────────────────
    def try_claim_prewarm(self, throttle: float) -> bool:
        """Returns True if caller should proceed with prewarm."""
        with self._prewarm_lock:
            now = time.time()
            if now - self.last_prewarm_time < self.prewarm_throttle:
                return False
            self.last_prewarm_time = now
            return True

    def set_prewarm_throttle(self, val: float):
        with self._prewarm_lock:
            self.prewarm_throttle = val

    # ── Trade Log ─────────────────────────────────────────────────────────────
    def log_trade_action(self, action: str, symbol: str, mint: str,
                         mc_usd: float, sig: str = "", extra: str = ""):
        with self._trade_log_lock:
            return {
                "action": action,
                "symbol": symbol,
                "mint": mint,
                "mc_usd": mc_usd,
                "sig": sig,
                "extra": extra,
                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
            }
