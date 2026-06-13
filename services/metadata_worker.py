#!/usr/bin/env python3
"""
services/metadata_worker.py — Multi-Threaded I/O Bound IPFS Retrieval & Domain Scraping Pool

Active worker framework using a structured queue (queue.Queue) coupled with
a pool of persistent validation threads.

Workers process validation payloads sequentially:
  1. Pull records from the ingestion pipe (state.pending_metadata)
  2. IPFS fetch across multi-gateway configuration array
  3. Execute targeted domain scanning tasks (social links, cross-reference)
  4. Populate valid entries into the state engine's watchlist container
"""

import json
import threading
import time
import urllib.request
import urllib.error
import re
from urllib.parse import urlparse

from config import BROWSER_HEADERS, CREATOR_SPAM_LIMIT
from core.state import StateEngine
from core.audit_logger import audit_log
from services.execution_engine import scan_website_for_mint


class MetadataWorker:
    """
    Background metadata validation thread pool.

    Workers consume from state.pending_metadata (a deque), fetch IPFS metadata,
    validate social links and cross-references, and add passing tokens to the
    backend watchlist.
    """

    def __init__(self, state: StateEngine, csv_manager, json_manager,
                 num_workers: int = 2):
        self.state = state
        self.csv = csv_manager
        self.json_mgr = json_manager
        self.num_workers = num_workers
        self._workers = []

    def start(self):
        """Launch worker threads."""
        for i in range(self.num_workers):
            t = threading.Thread(target=self._worker_loop, args=(i,), daemon=True)
            t.start()
            self._workers.append(t)

    def _worker_loop(self, worker_id: int):
        """Main worker loop: poll state.pending_metadata, validate, add to watchlist."""
        while True:
            time.sleep(0.05)
            item = self.state.pop_metadata_item()
            if item is None:
                time.sleep(0.1)
                continue

            try:
                self._process_item(item)
            except Exception as e:
                print(f"  [META-WORKER {worker_id}] Error: {e}", flush=True)

    def _process_item(self, item: dict):
        """Validate one pending metadata item and add to watchlist if it passes."""
        mint = item["mint"]
        symbol = item["symbol"]
        uri = item["uri"]
        cname = item["coin_name"]
        creator = item["creator"]
        data = item["data"]

        # ── Run validation ──────────────────────────────────────────────────
        allowed, reason, detail = self._check_token_metadata(
            uri, symbol, cname, data.get("symbol") or symbol or ""
        )
        if not allowed:
            audit_log("FILTER", symbol, mint, reason, detail[:100])
            print(f"  [FILTER] Skipped {symbol} — {reason}: {detail[:60]}", flush=True)
            self.state.set_creation_filtered(mint, {
                "symbol": symbol, "reason": reason, "detail": detail[:100],
            })
            return

        # ── ALL FILTERS PASSED → add to watchlist ────────────────────────────
        self._add_to_watchlist(mint, symbol, creator, uri)

    def _add_to_watchlist(self, mint: str, symbol: str, creator: str, uri: str):
        """Add token to the backend watchlist with social dedup checks."""
        active_mints = self.state.get_position_mints()
        now_ts = time.time()

        # TTL eviction
        watchlist = self.state.get_watchlist()
        stale = [
            m for m, e in watchlist.items()
            if m not in active_mints
            and now_ts - e.get("created_at", now_ts) > 600
        ]
        for m in stale:
            self.state.pop_watchlist(m)

        # Creator-spam guard
        creator_count = sum(
            1 for e in self.state.get_watchlist().values()
            if e.get("creator") == creator and creator
        )
        if creator_count >= CREATOR_SPAM_LIMIT:
            audit_log("FILTER", symbol, mint, "CREATOR_SPAM", f"creator already has {creator_count} tokens")
            print(f"  [FILTER] Skipped {symbol} — creator {creator[:14]}… already has "
                  f"{creator_count} tokens in watchlist", flush=True)
            self.state.log_token_event(mint, symbol, creator, "FILTERED",
                                       status="METADATA_FILTER", reason="CREATOR_SPAM",
                                       detail=f"creator already has {creator_count} tokens")
            return

        # ── Fetch social links from IPFS metadata ────────────────────────────
        website_url, twitter_url = self._fetch_social_links(uri)

        # ── Duplicate social URL check ───────────────────────────────────────
        if website_url and self.state.is_website_seen(website_url):
            audit_log("SOCIAL_DUP", symbol, mint, "DUPLICATE_WEBSITE", website_url[:80])
            print(f"  [SOCIAL DUP] {symbol} — duplicate website: {website_url[:50]}", flush=True)
            self.state.log_token_event(mint, symbol, creator, "FILTERED",
                                       status="METADATA_FILTER", reason="DUPLICATE_SOCIAL",
                                       detail=f"DUPLICATE_WEBSITE: {website_url[:50]}")
            return
        if twitter_url and self.state.is_twitter_seen(twitter_url):
            audit_log("SOCIAL_DUP", symbol, mint, "DUPLICATE_TWITTER", twitter_url[:80])
            print(f"  [SOCIAL DUP] {symbol} — duplicate twitter: {twitter_url[:50]}", flush=True)
            self.state.log_token_event(mint, symbol, creator, "FILTERED",
                                       status="METADATA_FILTER", reason="DUPLICATE_SOCIAL",
                                       detail=f"DUPLICATE_TWITTER: {twitter_url[:50]}")
            return

        # ── Register social URLs as seen ─────────────────────────────────────
        if website_url:
            self.state.add_seen_website(website_url)
        if twitter_url:
            self.state.add_seen_twitter(twitter_url)

        # ── Add to watchlist (with website_scanned flag) ─────────────────────
        self.state.set_watchlist_entry(mint, {
            "symbol": symbol,
            "buy_pending": False,
            "created_at": now_ts,
            "creator": creator or "",
            "migrated": False,
            "website_url": website_url,
            "website_scanned": True,   # start scan thread immediately
            "website_verified": None,  # will be updated by scan thread
        })
        self.state.log_token_event(mint, symbol, creator or "", "WATCHLIST",
                                   status="WATCHING",
                                   detail="passed all filters — awaiting entry MC")
        wl_len = len(self.state.get_watchlist())
        audit_log("WATCH", symbol, mint, "ALL_FILTERS_PASSED", f"{wl_len} watching")
        print(f"  [WATCH] {symbol}  mint={mint[:14]}…  ({wl_len} watching)", flush=True)

        # ── Website scan (parallel) + Jito prefilter monitoring ──────────────
        # Both run independently in background threads. The Jito monitor
        # uses a 5s wait + 15s retry window and won't RPC until Helius
        # has had time to index. The website scan runs immediately.
        if website_url:
            threading.Thread(
                target=lambda: scan_website_for_mint(mint, website_url, symbol, self.state),
                daemon=True,
            ).start()

        # Register for Jito bundle monitoring (non-blocking, background thread)
        prefilter = getattr(self.state, 'jito_prefilter', None)
        if prefilter:
            prefilter.monitor_token(mint, symbol)

    # ── Metadata Validation ──────────────────────────────────────────────────
    def _check_token_metadata(self, uri: str, symbol: str, coin_name: str,
                              coin_symbol: str) -> tuple:
        """
        Reusable metadata validation. Returns (allowed: bool, reason: str, detail: str).

        Respects the live social_requirement setting from trade_settings.
        """
        req_mode = self.state.get_setting("social_requirement") or "any"

        # ── Fetch URI metadata ───────────────────────────────────────────────
        try:
            req = urllib.request.Request(uri, headers=BROWSER_HEADERS)
            with urllib.request.urlopen(req, timeout=5) as resp:
                meta = json.loads(resp.read())
        except Exception as exc:
            return (False, "META_FETCH_FAILED", str(exc)[:100])

        twitter = (meta.get("twitter") or "").strip()
        website = (meta.get("website") or "").strip()

        if twitter and "status" in twitter.lower():
            return (False, "TWEET_LINK", twitter[:60])

        has_x_account = bool(twitter and "x.com/" in twitter)
        has_website_only = bool(website and website.startswith("http"))

        # ── Apply social requirement filter ──────────────────────────────────
        if req_mode == "bare_website":
            if not has_website_only:
                return (False, "SOCIAL_REQ_FAILED", f"no website found (mode={req_mode})")
            parsed_w = urlparse(website)
            if parsed_w.path.strip("/"):
                return (False, "PATH_IN_URL", f"url has path '{parsed_w.path[:50]}'; only bare domains allowed")
            has_x_account = False  # bare_website ignores x.com

        elif req_mode == "website_only":
            if not has_website_only:
                return (False, "SOCIAL_REQ_FAILED", f"website required but none found (mode={req_mode})")

        elif req_mode == "twitter_only":
            if not has_x_account:
                return (False, "SOCIAL_REQ_FAILED", f"x.com account required but none found (mode={req_mode})")

        elif req_mode == "both":
            if not has_website_only:
                return (False, "SOCIAL_REQ_FAILED", "website required but none found (mode=both)")
            if not has_x_account:
                return (False, "SOCIAL_REQ_FAILED", "x.com account required but none found (mode=both)")

        else:  # "any"
            if not (has_x_account or has_website_only):
                return (False, "NO_SOCIAL_LINKS", "neither website nor x.com account found")

        # ── Website: must be bare domain ─────────────────────────────────────
        if has_website_only and req_mode != "twitter_only":
            parsed_w = urlparse(website)
            if parsed_w.path.strip("/"):
                return (False, "PATH_IN_URL", f"url has path '{parsed_w.path[:50]}'; only bare domains allowed")

        # ── Cross-reference checks ───────────────────────────────────────────
        ref_ok = True
        ref_reason = ""
        coin_lower = coin_name.lower()
        sym_lower = (coin_symbol or "").lower()

        def _match_coin(text: str) -> bool:
            text_lower = text.lower()
            if coin_lower and coin_lower in text_lower:
                return True
            if sym_lower and sym_lower != coin_lower and sym_lower in text_lower:
                return True
            coins = set(coin_lower.replace("-", " ").replace("_", " ").split())
            if sym_lower != coin_lower:
                coins.update(sym_lower.replace("-", " ").replace("_", " ").split())
            text_words = set(text_lower.replace("-", " ").replace("_", " ").split())
            return bool(coins & text_words)

        # ── Website cross-reference ──────────────────────────────────────────
        if has_website_only:
            page_title = ""
            page_text = ""
            html = ""
            try:
                wreq = urllib.request.Request(website, headers=BROWSER_HEADERS)
                with urllib.request.urlopen(wreq, timeout=5) as wresp:
                    html = wresp.read().decode("utf-8", errors="ignore")
                title_match = re.search(r"<title[^>]*>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
                page_title = title_match.group(1).strip() if title_match else ""
            except Exception:
                pass

            if not page_title or not _match_coin(page_title):
                ref_ok = False
                ref_reason = f"website title '{page_title[:40]}' doesn't match coin"

            # ── x.com username matches website domain ────────────────────────
            if ref_ok and has_x_account:
                x_match = re.search(r"x\.com/([^/?]+)", twitter)
                parsed = urlparse(website)
                domain = parsed.netloc.lower()
                if domain.startswith("www."):
                    domain = domain[4:]
                base_name = domain.rsplit(".", 1)[0]
                if x_match:
                    x_username = x_match.group(1).lower()
                    if x_username not in base_name and base_name not in x_username:
                        ref_ok = False
                        ref_reason = f"x.com '{x_username}' doesn't match domain '{base_name}'"

            if not ref_ok:
                return (False, "CROSS_REF_FAILED", ref_reason)

            # ── Website content: must reference pump.fun or mint address ──────
            if html:
                page_text = re.sub(r'<[^>]+>', ' ', html)
                page_text = re.sub(r'\s+', ' ', page_text).strip()
                has_pumpfun_ref = "pump.fun" in page_text.lower()
                has_mint = bool(re.search(r'\b[1-9A-HJ-NP-Za-km-z]{32,44}\b', page_text))
                if not has_pumpfun_ref and not has_mint:
                    return (False, "NO_PUMPFUN_OR_MINT",
                            "website content doesn't reference pump.fun or contract address")

        # ── x.com-only (no website) — username matches coin name ─────────────
        if not has_website_only and has_x_account:
            x_match = re.search(r"x\.com/([^/?]+)", twitter)
            if x_match:
                x_username = x_match.group(1).lower()
                if not _match_coin(x_username):
                    return (False, "X_REF_FAILED", f"x={x_username} coin='{coin_name}' sym='{sym_lower}'")

        return (True, "", "")

    @staticmethod
    def _fetch_social_links(uri: str) -> tuple:
        """Fetch IPFS metadata and extract website/twitter URLs."""
        try:
            req = urllib.request.Request(uri, headers=BROWSER_HEADERS)
            with urllib.request.urlopen(req, timeout=5) as resp:
                meta = json.loads(resp.read())
            website_url = (meta.get("website") or "").strip()
            twitter_url = (meta.get("twitter") or "").strip()
            return website_url, twitter_url
        except Exception:
            return "", ""
