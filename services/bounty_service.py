"""
services/bounty_service.py — GO Bounties Monitor & Token Injector

Runs as an async coroutine inside main.py (alongside the other streams).
Watches the GO Bounties Solana program (goGzNY...) for CreateBountyAndPublish
instructions. When one fires:

  1. Extracts the bounty UUID from instruction data
  2. Fetches bounty metadata from pump.fun API → gets linked token_mint
  3. Fetches token metadata from pump.fun API
  4. Injects the token into the backend watchlist (BYPASSING ALL normal filters)
  5. Registers the bounty info in state.bounty_tokens
  6. Broadcasts via PriceBroadcaster for real-time front-end updates

The front-end renders ONLY tokens that have a linked bounty — all other
filtering rules are overridden for bounty-linked tokens.
"""

import asyncio
import aiohttp
import json
import time
import struct
import re
from datetime import datetime, timezone
from base58 import b58decode

from solana.rpc.websocket_api import connect
from solana.rpc.commitment import Processed
from solders.rpc.config import RpcTransactionLogsFilterMentions
from solders.pubkey import Pubkey

from config import (
    GO_BOUNTIES_PROGRAM, API_BASE,
    PUMP_FUN_GO_API_TEMPLATES, BROWSER_HEADERS,
)
from core.state import StateEngine
from core.audit_logger import audit_log

# ─── Colors ───────────────────────────────────────────────────────────────────
GREEN  = "\033[92m"
YELLOW = "\033[93m"
RED    = "\033[91m"
CYAN   = "\033[96m"
BOLD   = "\033[1m"
RESET  = "\033[0m"

def _ts():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

def log(msg, color=""):
    print(f"{color}[BOUNTY {_ts()}] {msg}{RESET}", flush=True)

def alert_box(title, fields):
    print(f"\n{BOLD}{GREEN}══════════════════ NEW BOUNTY TOKEN ══════════════════{RESET}")
    print(f"{BOLD}{GREEN}  {title}{RESET}")
    for k, v in fields:
        print(f"    {CYAN}{k}:{RESET} {v}")
    print(f"{BOLD}{GREEN}═══════════════════════════════════════════════════════════{RESET}\n")


class BountyService:
    """
    Async service — monitors GO Bounties program for CreateBountyAndPublish
    and injects linked tokens into the dashboard, bypassing all filters.
    """

    def __init__(self, state: StateEngine, broadcaster=None):
        self.state = state
        self.broadcaster = broadcaster
        self._stop_requested = False
        self._bounties_found = 0
        self._tokens_injected = 0

    def request_stop(self):
        self._stop_requested = True

    async def run(self):
        log("Starting GO Bounties monitor...", GREEN)
        http_rpc, ws_rpc = self.state.get_helius_urls()
        log(f"WS: {ws_rpc[:50]}...", CYAN)
        log(f"Program ID: {GO_BOUNTIES_PROGRAM}", CYAN)

        connector = aiohttp.TCPConnector(limit=50)

        async with aiohttp.ClientSession(connector=connector) as http:
            while not self._stop_requested:
                try:
                    async with connect(ws_rpc) as ws:
                        program_pk = Pubkey.from_string(GO_BOUNTIES_PROGRAM)
                        filter_ = RpcTransactionLogsFilterMentions(program_pk)
                        await ws.logs_subscribe(filter_, commitment=Processed)
                        log("WebSocket connected ✅", GREEN)

                        async for raw_list in ws:
                            if self._stop_requested:
                                break
                            raw_list = raw_list if isinstance(raw_list, (list, tuple)) else [raw_list]
                            for raw_msg in raw_list:
                                try:
                                    await self._process_msg(raw_msg, http)
                                except Exception as e:
                                    log(f"Processing error: {e}", RED)

                except asyncio.CancelledError:
                    break
                except Exception as e:
                    log(f"Disconnected ({e}) — reconnecting in 5s...", RED)
                    await asyncio.sleep(5)
        log("Stopped.", YELLOW)

    # ── Message Processing Pipeline ──────────────────────────────────────────

    async def _process_msg(self, raw_msg, http: aiohttp.ClientSession):
        """
        Full pipeline:
          1. Parse WS notification
          2. Detect CreateBountyAndPublish log
          3. Fetch full tx
          4. Decode UUID from instruction data
          5. Fetch bounty metadata from pump.fun API → get token_mint
          6. Fetch token metadata
          7. Inject into dashboard
        """
        # --- Parse WS notification ---
        notification = self._extract_notification(raw_msg)
        if notification is None:
            return

        logs, sig = self._extract_logs(notification)
        if not logs or not any("CreateBountyAndPublish" in l for l in logs):
            return

        # Skip already processed
        if self.state.get_bounty_token(sig + "_sig"):
            return

        log(f"🔥 CreateBountyAndPublish detected! sig={sig[:50]}...", GREEN)

        # --- Fetch transaction ---
        tx = await self._fetch_tx(http, sig)
        if not tx:
            log("   ⚠ Cannot fetch tx", YELLOW)
            return

        # --- Decode UUID + metadata_uri from on-chain data ---
        uuid_str, metadata_uri = self._decode_uuid_and_uri(tx)
        if not uuid_str and not metadata_uri:
            log("   ⚠ Cannot decode UUID or metadata_uri from tx", YELLOW)
            return
        if uuid_str:
            log(f"   Bounty UUID: {uuid_str}", CYAN)

        # --- Extract on-chain info (always available) ---
        onchain = self._extract_onchain_info(tx, sig)
        reward_mint = onchain.get("reward_mint", "").strip()

        # --- Fetch bounty metadata → get linked token_mint ---
        bounty_meta = None
        if uuid_str:
            bounty_meta = await self._fetch_bounty_meta(http, uuid_str)

        # If API failed and we have a metadata_uri, try fetching it directly
        if not bounty_meta and metadata_uri:
            log(f"   Trying metadata_uri directly: {metadata_uri[:80]}...", CYAN)
            bounty_meta = await self._fetch_metadata_uri(http, metadata_uri)

        # Last resort: scrape the GO page for the promoted token mint
        if not bounty_meta and uuid_str:
            log(f"   Scraping GO page for token mint...", CYAN)
            bounty_meta = await self._scrape_bounty_page(http, uuid_str)

        bounty_title = ""
        token_mint = reward_mint  # fallback: use on-chain reward_mint

        if bounty_meta:
            api_mint = (bounty_meta.get("mint") or bounty_meta.get("tokenMint") or
                        bounty_meta.get("token_mint") or "").strip()
            # Look for mint in deeper fields
            if not api_mint:
                for key in ("mint", "token", "tokenMint", "token_mint", "address"):
                    val = bounty_meta.get(key, "")
                    if isinstance(val, str) and len(val) > 30 and val.strip():
                        api_mint = val.strip()
                        break
            if api_mint:
                token_mint = api_mint
                log(f"   Found promoted token_mint from metadata: {token_mint[:20]}...", CYAN)
            bounty_title = bounty_meta.get("title") or bounty_meta.get("name") or ""

        if not token_mint or token_mint == "So11111111111111111111111111111111111111112":
            log(f"   ⚠ Only have WSOL reward_mint — cannot determine promoted token. "
                f"Bounty URL: https://pump.fun/go/{uuid_str if uuid_str else ''}", YELLOW)
            # Still log it for tracking but don't inject
            self.state.add_bounty_token(sig + "_sig", {"seen": True, "uuid": uuid_str,
                                                        "metadata_uri": metadata_uri})
            return

        log(f"   Linked token_mint: {token_mint[:20]}...", CYAN)

        # --- Fetch token metadata ---
        token_meta = await self._fetch_token_meta(http, token_mint)
        symbol = token_meta.get("symbol", "?") if token_meta else "?"

        # --- Register bounty in state ---
        bounty_info = {
            "bounty_uuid": uuid_str,
            "reward_type": onchain.get("reward_type", "?"),
            "reward_mint": onchain.get("reward_mint", ""),
            "title": bounty_title,
            "bounty_pda": onchain.get("bounty_pda", ""),
            "creator": onchain.get("creator", ""),
            "signature": sig,
            "detected_at": time.time(),
            "token_symbol": symbol,
        }
        self.state.add_bounty_token(token_mint, bounty_info)
        self.state.add_bounty_token(sig + "_sig", {"seen": True})  # dedup
        self._bounties_found += 1

        # --- INJECT INTO DASHBOARD (bypasses ALL filters) ---
        self._inject_token(token_mint, symbol, token_meta, bounty_info)

        # --- Alert ---
        t_short = token_mint[:20] + "..." if len(token_mint) > 20 else token_mint
        fields = [
            ("Symbol", symbol),
            ("Bounty Title", bounty_title or "(no title)"),
            ("Reward Type", onchain.get("reward_type", "?")),
            ("Token Mint", t_short),
            ("Bounty URL", f"https://pump.fun/go/{uuid_str}"),
            ("Time (UTC)", onchain.get("timestamp_utc", _ts())),
        ]
        alert_box(f"{symbol or '?'} — new bounty linked!", fields)
        audit_log("BOUNTY", symbol or "?", token_mint, "BOUNTY_DETECTED",
                  f"reward={onchain.get('reward_type')} uuid={uuid_str[:10]}")

    # ── Token Injection (bypasses all filters) ───────────────────────────────

    def _inject_token(self, mint: str, symbol: str, token_meta: dict | None,
                      bounty_info: dict):
        """Add a bounty-linked token to the watchlist with zero filtering."""
        now_ts = time.time()
        creator = ""
        if token_meta:
            creator = token_meta.get("creator") or ""
        if not creator:
            creator = bounty_info.get("creator", "")

        if creator:
            self.state.set_creator(mint, creator)

        self.state.log_token_event(mint, symbol or "?", creator, "BOUNTY_INJECTED",
                                   status="BOUNTY",
                                   detail="token linked to a GO Bounty — no filters applied")

        self.state.set_watchlist_entry(mint, {
            "symbol": symbol or "?",
            "buy_pending": False,
            "created_at": now_ts,
            "creator": creator,
            "migrated": False,
            "website_url": "",
            "website_scanned": True,
            "website_verified": True,
            "is_bounty_token": True,
        })

        # Ensure pumpdev/pumpportal streams pick up this mint for price updates
        self.state.add_mint_to_subscribe(mint)

        # Seed price (always seed so stale timer starts ticking)
        mc = 0
        ath = 0
        if token_meta:
            mc = float(token_meta.get("usd_market_cap") or token_meta.get("market_cap") or 0)
            ath = float(token_meta.get("ath_usd_market_cap") or
                        token_meta.get("ath_market_cap") or mc or 0)
        self.state.update_price(mint, mc, ath)

        self._tokens_injected += 1
        wl_len = len(self.state.get_watchlist())
        print(f"  [BOUNTY INJECT] {symbol or '?'} — injected (bounty-linked)  "
              f"({wl_len} watching)", flush=True)

        if self.broadcaster and mc > 0:
            self.broadcaster.broadcast(mint, mc)

    # ── WS Notification Parsing ─────────────────────────────────────────────

    def _extract_notification(self, raw_msg):
        r = getattr(raw_msg, 'result', None)
        # Subscription confirmation
        if r is not None and hasattr(r, 'subscription') and not hasattr(r, 'value'):
            return None
        notification = None
        if r is not None and hasattr(r, 'value'):
            notification = r.value
        return notification

    def _extract_logs(self, notification):
        if hasattr(notification, 'logs'):
            logs = list(notification.logs) if not isinstance(notification.logs, (list, tuple)) else notification.logs
            sig = str(getattr(notification, 'signature', ''))
        elif isinstance(notification, dict):
            logs = notification.get('logs', [])
            sig = str(notification.get('signature', ''))
        else:
            logs = []
            sig = ''
        if not isinstance(logs, (list, tuple)):
            logs = list(logs) if hasattr(logs, '__iter__') else []
        return logs, sig

    # ── Transaction Fetching ────────────────────────────────────────────────

    async def _fetch_tx(self, session, sig, max_retries=8, delay=1):
        http_rpc, _ = self.state.get_helius_urls()
        commitments = ["confirmed", "finalized"]
        for attempt in range(max_retries):
            commit = commitments[0] if attempt < 3 else commitments[1]
            payload = {
                "jsonrpc": "2.0", "id": 1,
                "method": "getTransaction",
                "params": [sig, {
                    "encoding": "jsonParsed",
                    "maxSupportedTransactionVersion": 0,
                    "commitment": commit,
                }]
            }
            try:
                async with session.post(http_rpc, json=payload) as resp:
                    data = await resp.json()
                    if "error" in data:
                        return None
                    if data.get("result"):
                        return data["result"]
            except Exception:
                pass
            if attempt < max_retries - 1:
                await asyncio.sleep(delay * (attempt + 1))
        return None

    # ── UUID & Metadata URI Decoding ──────────────────────────────────────

    def _decode_uuid_and_uri(self, tx_result):
        """
        Decode both the UUID and metadata_uri from the instruction data.

        Anchor Borsh layout for create_bounty_and_publish args:
          [0-7]    8 bytes: instruction discriminator
          [8-15]   8 bytes: bounty_id (u64, LE)
          [16-47]  32 bytes: metadata_hash
          [48-51]  4 bytes: metadata_uri length (u32, LE)
          [52-...] N bytes: metadata_uri (UTF-8 string)
          [...]    8 bytes: expiry_ts (i64)
          [...]    8 bytes: initial_reward_amount (u64)

        Returns (uuid_str, metadata_uri). Either can be empty.
        """
        msg = tx_result.get("transaction", {}).get("message", {})
        acct_keys = msg.get("accountKeys", []) or msg.get("accounts", [])
        instructions = list(msg.get("instructions", []))

        meta = tx_result.get("meta", {})
        for grp in meta.get("innerInstructions", []):
            instructions.extend(grp.get("instructions", []))

        for ix in instructions:
            pid = ix.get("programId", "")
            if not pid:
                pid_idx = ix.get("programIdIndex", -1)
                if 0 <= pid_idx < len(acct_keys):
                    entry = acct_keys[pid_idx]
                    pid = entry.get("pubkey", "") if isinstance(entry, dict) else str(entry)
            if pid != GO_BOUNTIES_PROGRAM:
                continue

            raw_data = ix.get("data", "")
            if not raw_data:
                continue

            try:
                data_bytes = b58decode(raw_data)

                # Extract metadata_uri from instruction data
                STRING_OFFSET = 48
                if len(data_bytes) < STRING_OFFSET + 4:
                    continue

                uri_len = struct.unpack('<I', data_bytes[STRING_OFFSET:STRING_OFFSET + 4])[0]
                if uri_len <= 0 or uri_len > 2048:
                    continue

                uri_start = STRING_OFFSET + 4
                if uri_start + uri_len > len(data_bytes):
                    continue

                metadata_uri = data_bytes[uri_start:uri_start + uri_len].decode('utf-8', errors='replace')

                # Extract UUID from the URI
                uuid_match = re.search(
                    r'([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})',
                    metadata_uri, re.IGNORECASE
                )
                uuid_str = uuid_match.group(1).lower() if uuid_match else ""
                return uuid_str, metadata_uri

            except Exception:
                pass
        return "", ""

    async def _fetch_metadata_uri(self, session, raw_uri: str):
        """Fetch an IPFS or HTTP metadata URI and extract token info."""
        urls = [raw_uri]
        if raw_uri.startswith("ipfs://"):
            cid = raw_uri[7:]
            for gw in ["https://cloudflare-ipfs.com/ipfs/",
                       "https://gateway.pinata.cloud/ipfs/",
                       "https://ipfs.io/ipfs/"]:
                urls.append(gw + cid)
        elif raw_uri.startswith("/ipfs/"):
            for gw in ["https://cloudflare-ipfs.com",
                       "https://gateway.pinata.cloud",
                       "https://ipfs.io"]:
                urls.append(gw + raw_uri)

        for url in urls:
            try:
                async with session.get(url, timeout=10, headers=BROWSER_HEADERS) as resp:
                    if resp.status == 200:
                        return await resp.json()
            except Exception:
                pass
        return None

    async def _scrape_bounty_page(self, session, uuid_str: str):
        """Scrape the pump.fun GO page for the promoted token mint."""
        url = f"https://pump.fun/go/{uuid_str}"
        try:
            async with session.get(url, timeout=10, headers=BROWSER_HEADERS) as resp:
                if resp.status == 200:
                    text = await resp.text()
                    # Look for pump.fun token mints in the page (Next.js RSC data)
                    mints = re.findall(r'[1-9A-HJ-NP-Za-km-z]{32,44}', text)
                    pump_mints = [m for m in mints if m.endswith('pump')]
                    if pump_mints:
                        # Return the most common mint (deduped)
                        from collections import Counter
                        most_common = Counter(pump_mints).most_common(1)
                        if most_common:
                            mint = most_common[0][0]
                            return {"token_mint": mint, "title": "", "name": ""}
        except Exception:
            pass
        return None

    async def _fetch_bounty_meta(self, session, uuid_or_uri: str):
        """Fetch bounty details from pump.fun API or metadata URI."""
        # If it looks like a UUID, try the standard templates
        uuid_pat = r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
        if re.match(uuid_pat, uuid_or_uri, re.IGNORECASE):
            urls = [tpl.replace("{uuid}", uuid_or_uri) for tpl in PUMP_FUN_GO_API_TEMPLATES]
        else:
            # It's likely a metadata URI (IPFS or similar) — try it directly
            urls = [uuid_or_uri]
            # Also add gateway-prefixed IPFS variants
            if uuid_or_uri.startswith("ipfs://"):
                cid = uuid_or_uri[7:]
                for gw in ["https://cloudflare-ipfs.com/ipfs/",
                           "https://gateway.pinata.cloud/ipfs/",
                           "https://ipfs.io/ipfs/"]:
                    urls.append(gw + cid)

        for url in urls:
            try:
                async with session.get(url, timeout=10, headers=BROWSER_HEADERS) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        # If we got JSON, try to extract the actual UUID
                        if not re.match(uuid_pat, uuid_or_uri, re.IGNORECASE):
                            for key in ("uuid", "id", "bounty_uuid", "bountyId", "_id"):
                                val = data.get(key, "")
                                if val and re.match(uuid_pat, str(val), re.IGNORECASE):
                                    return data
                        return data
            except Exception:
                pass
        return None

    # ── On-chain info extraction ─────────────────────────────────────────────

    def _extract_onchain_info(self, tx_result, sig):
        """Pull reward_mint, reward_type, creator, bounty_pda from the tx."""
        block_time = tx_result.get("blockTime", 0)
        ts_utc = (
            datetime.fromtimestamp(block_time, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            if block_time else _ts()
        )

        msg = tx_result.get("transaction", {}).get("message", {})
        acct_keys = msg.get("accountKeys", []) or msg.get("accounts", [])

        def resolve(raw_key):
            if isinstance(raw_key, int):
                entry = acct_keys[raw_key] if raw_key < len(acct_keys) else None
                return entry.get("pubkey", "") if isinstance(entry, dict) else (str(entry) if entry else "")
            if isinstance(raw_key, dict):
                return raw_key.get("pubkey", "")
            return str(raw_key) if raw_key else ""

        creator = resolve(acct_keys[0] if acct_keys else "")

        instructions = msg.get("instructions", [])
        meta = tx_result.get("meta", {})
        for grp in meta.get("innerInstructions", []):
            instructions.extend(grp.get("instructions", []))

        target = None
        for ix in instructions:
            pid = ix.get("programId", "")
            if not pid:
                pid_idx = ix.get("programIdIndex", -1)
                if 0 <= pid_idx < len(acct_keys):
                    pid = resolve(acct_keys[pid_idx])
            if pid == GO_BOUNTIES_PROGRAM:
                target = ix
                break

        if not target:
            return {"timestamp_utc": ts_utc, "signature": sig, "creator": creator}

        raw_accts = target.get("accounts", [])
        resolved = [resolve(a) for a in raw_accts]

        def a(idx):
            return resolved[idx] if idx < len(resolved) else ""

        bounty_pda = a(4)
        reward_mint = a(3)
        token_program = a(9)

        if "Tokenkeg" in token_program:
            prog_type = "SPL (Tokenkeg)"
        elif "Tokenz" in token_program or "Token-2022" in token_program:
            prog_type = "Token-2022"
        else:
            prog_type = "?"

        is_wsol = "So11111111111111111111111111111111111111112" in reward_mint if reward_mint else False

        if not reward_mint:
            reward_type = "Unknown"
        elif is_wsol:
            reward_type = "SOL/WSOL"
        else:
            reward_type = f"Token ({prog_type})"

        return {
            "timestamp_utc": ts_utc,
            "signature": sig,
            "creator": creator,
            "bounty_pda": bounty_pda,
            "reward_mint": reward_mint,
            "reward_type": reward_type,
            "token_program": token_program,
        }



    async def _fetch_token_meta(self, session, mint: str):
        """Fetch token details from pump.fun API."""
        try:
            url = f"{API_BASE}{mint}"
            async with session.get(url, timeout=10) as resp:
                if resp.status == 200:
                    return await resp.json()
        except Exception:
            pass
        return None

    # ── Properties ──────────────────────────────────────────────────────────

    @property
    def bounty_count(self):
        return self._bounties_found

    @property
    def token_injection_count(self):
        return self._tokens_injected
