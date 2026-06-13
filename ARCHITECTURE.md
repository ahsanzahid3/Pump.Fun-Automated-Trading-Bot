# Pump.fun Terminal — Complete System Architecture

> **Version:** Modular Refactor (18 Python files, 12 JS modules)
> **Root:** `pump_terminal/` — fully portable, copy anywhere

---

## Table of Contents

1. [Directory Structure](#directory-structure)
2. [Configuration Reference (config.py)](#configuration-reference)
3. [Module Deep-Dive (Python)](#module-deep-dive-python)
4. [Module Deep-Dive (JavaScript)](#module-deep-dive-javascript)
5. [Startup Sequence (main.py)](#startup-sequence)
6. [Data Flow Map](#data-flow-map)
7. [Threading Model](#threading-model)
8. [WebSocket Architecture](#websocket-architecture)
9. [API Endpoint Reference](#api-endpoint-reference)
10. [Settings Reference](#settings-reference)
11. [Feature Playbook](#feature-playbook)

---

## Directory Structure

```
pump_terminal/                              # Portable root — BASE_DIR
├── main.py                                 # Bootstrapper, orchestrator, signal handler
├── config.py                               # All constants, paths, API config
├── __init__.py                             # Package marker
│
├── data/                                   # Runtime data (auto-created)
│   ├── combined_blacklist.csv              # Merged master/funded wallet blacklist
│   ├── seen_socials.json                   # Persisted website/twitter dedup table
│   ├── Helius.txt                          # Helius API keys (one per line)
│   ├── newtokens-results.csv               # Token creation log
│   ├── winners_losers.csv                  # Trade results
│   ├── filtered-trades.csv                 # Filtered token log
│   ├── removed_tokens.csv                  # Pruned/removed tokens
│   ├── trade-log.txt                       # Human-readable trade log
│   ├── token_log.csv                       # Full lifecycle event log
│   └── audit_log.csv                       # Non-blocking audit trail (auto-created)
│
├── static/                                 # Front-end served to browser
│   ├── index.html                          # Dashboard shell
│   ├── styles.css                          # All styling
│   └── js/                                 # 12 modular JS files
│       ├── main.js                         # Bootstrap entry point
│       ├── config.js                       # Front-end constants
│       ├── state.js                        # Front-end shared state
│       ├── ui.js                           # Formatting helpers
│       ├── console.js                      # In-page console interceptor
│       ├── api.js                          # HTTP fetch wrappers
│       ├── sidebar.js                      # Price bucket sidebar
│       ├── settings.js                     # Settings panel UI
│       ├── session.js                      # Token log + session save/load
│       ├── tokens.js                       # WebSocket + token rendering + polling
│       ├── wallet.js                       # Wallet position UI
│       └── profit.js                       # Profitability meter grid
│
├── core/                                   # Shared infrastructure
│   ├── __init__.py
│   ├── state.py                            # Thread-safe in-memory state engine
│   ├── logger.py                           # stdout/stderr interceptor for web UI
│   └── audit_logger.py                     # Non-blocking queue-based CSV audit writer
│
├── storage/                                # File I/O layer
│   ├── __init__.py
│   ├── csv_manager.py                      # Append-only CSV writes (7 isolated locks)
│   └── json_manager.py                     # Atomic JSON persistence
│
├── streams/                                # Network ingestion layer
│   ├── __init__.py
│   ├── base_stream.py                      # Abstract WebSocket base (auto-reconnect + backoff)
│   ├── pumpportal_stream.py                # Token creation + fast filtering
│   ├── pumpdev_stream.py                   # Live price feed (sub-100ms)
│   └── helius_stream.py                    # On-chain TX confirmation
│
└── services/                               # Processing layer
    ├── __init__.py
    ├── execution_engine.py                 # 100ms decision loop (entry/exit/crash)
    ├── metadata_worker.py                  # IPFS + social validation thread pool
    ├── web_server.py                       # HTTP API + static file server
    ├── price_broadcaster.py                # WS bridge: backend prices → browser
    └── jito_worker.py                      # Jito MEV prefilter on watchlist entry
```

---

## Configuration Reference

### File Paths (all resolve under `data/`)

| Constant | File | Purpose |
|----------|------|---------|
| `CSV_FILE` | `data/newtokens-results.csv` | Token creation log |
| `TRADES_CSV_FILE` | `data/winners_losers.csv` | Trade outcomes |
| `TRADE_LOG_FILE` | `data/trade-log.txt` | Human-readable trade history |
| `FILTERED_CSV` | `data/filtered-trades.csv` | Filtered-out tokens log |
| `REMOVED_TOKENS_CSV` | `data/removed_tokens.csv` | Pruned/removed tokens |
| `TOKEN_LOG_PATH` | `data/token_log.csv` | Full lifecycle audit trail |
| `BLACKLIST_CSV` | `data/combined_blacklist.csv` | Merged wallet/mint blacklist |
| `SEEN_SOCIALS_PATH` | `data/seen_socials.json` | Website/twitter dedup table |
| `HELIUS_KEYS_PATH` | `data/Helius.txt` | One Helius API key per line |
| `AUDIT_CSV` | `data/audit_log.csv` | Auto-created by audit_logger.py |

### Network Endpoints

| Constant | Value | Used By |
|----------|-------|---------|
| `PUMPPORTAL_WS_URI` | `wss://pumpportal.fun/api/data?...` | `PumpPortalStream` |
| `PUMPDEV_WS_URI` | `wss://pumpdev.io/ws` | `PumpDevStream` |
| `HELIUS_WSS_TEMPLATE` | `wss://mainnet.helius-rpc.com/?api-key={key}` | `HeliusStream` |
| `HELIUS_HTTP_TEMPLATE` | `https://mainnet.helius-rpc.com/?api-key={key}` | `JitoPrefilter` |
| `TRADE_URL` | `https://pumpportal.fun/api/trade?api-key=...` | `ExecutionEngine` |
| `API_BASE` | `https://frontend-api-v3.pump.fun/coins/` | Wallet data |
| `SOLANA_RPC` | `https://api.mainnet-beta.solana.com` | Fallback RPC |

### Constants

| Constant | Default | Purpose |
|----------|---------|---------|
| `PORT` | 8080 | HTTP server port |
| `PUMP_AMM_THRESHOLD` | 36,000 | Pump AMM graduation MC |
| `WATCHLIST_TTL` | 600s | Max time token stays in watchlist |
| `CREATOR_SPAM_LIMIT` | 3 | Max identical creators in watchlist |
| `CRASH_WINDOW_SECONDS` | 10 | Crash detection window |
| `CRASH_FLOOR_MC` | 2,400 | Crash detection floor |
| `SELL_RATE_LIMIT_COOLDOWN` | 35s | Cooldown after sell |
| `BROWSER_HEADERS` | Chrome UA + Accept JSON | HTTP request headers |

### IPFS Multi-Gateway Pool

```
IPFS_GATEWAYS = [
    "https://cloudflare-ipfs.com/ipfs/",
    "https://gateway.pinata.cloud/ipfs/",
    "https://ipfs.io/ipfs/",
]
```

### Default Trade Settings

```python
DEFAULT_TRADE_SETTINGS = {
    "jito_tip_sol":       0.00001,    # Jito MEV tip in SOL
    "priority_fee_sol":   0.0,        # Priority fee
    "entry_mc_usd":       25000,      # MC to trigger buy
    "target_mc_usd":      0,          # 0 = trailing stop only
    "target_profit_pct":  0,          # Profit target %
    "stop_loss_pct":      30,         # Trailing stop %
    "trail_after_tp_pct": 0,          # Re-trail after TP hit
    "social_requirement": "any",      # Filter: any/both/website_only/twitter_only/bare_website
    "sell_parallel":       3,         # Max parallel sells
    "buy_delay_seconds":   0,         # Delay before buy
    "buy_amount_sol":      0.007,     # Buy size in SOL
}
```

---

## Module Deep-Dive (Python)

### 1. `main.py` (368 lines) — System Bootstrapper

**Purpose:** Single entry point. Instantiates everything, coordinates startup in 5 phases.

**Called by:** `python -m pump_terminal.main`

**Dependencies:** Every module in the system — imports and wires them all.

**Key functions:**

| Function | What it does | When it runs |
|----------|-------------|--------------|
| `_force_utf8()` | Enables UTF-8 on Windows stdout | Phase 1 |
| `_load_helius_keys(state)` | Reads `data/Helius.txt` → state.helius_keys | Phase 2 |
| `_load_master_wallets(state)` | Reads `data/master_wallets.json` → funder map | Phase 2 |
| `_load_blacklist_csvs(state, csv)` | Loads `data/combined_blacklist.csv` → blacklist | Phase 2 |
| `_merge_blacklist_sources(state, csv)` | Merges master/funded CSVs into combined on first run | Phase 2 (if combined missing) |
| `_load_seen_socials(state, json)` | Loads website/twitter dedup set from disk | Phase 2 |
| `_fetch_sol_price(state)` | Gets SOL/USD from CoinGecko | Phase 2 |
| `_terminal_key_listener(state)` | Non-blocking stdin for M/E/T/+/- keys | Phase 3 |
| `_social_saver_loop(state, json)` | Persists `seen_socials.json` every 60s | Phase 3 (daemon thread) |
| `_token_log_saver_loop(state, csv)` | Flushes lifecycle CSV every 3s | Phase 3 (daemon thread) |
| `main()` | Async entry: wires streams + engine + broadcaster | Runs all coroutines |

**Startup order (5 phases):**

```
Phase 1: Core Infrastructure
  ├── Force UTF-8
  ├── Install logger interceptor
  ├── Create StateEngine, CsvManager, JsonManager
  └── Create ExecutionEngine → JitoPrefilter auto-starts

Phase 2: Load Persisted Data
  ├── _load_helius_keys()
  ├── _load_master_wallets()
  ├── _load_blacklist_csvs()
  ├── _load_seen_socials()
  └── _fetch_sol_price()

Phase 3: Launch Daemon Threads
  ├── MetadataWorker (2 validation threads)
  ├── Terminal key listener (M/E/T/+/-)
  ├── Social saver (every 60s)
  └── Token log saver (every 3s)

Phase 4: Banner

Phase 5: Concurrent Coroutines
  ├── Web server thread (http://localhost:8080/static/index.html)
  ├── PumpPortalStream.run()     (token ingestion)
  ├── PumpDevStream.run()        (price feed)
  ├── HeliusStream.run()         (tx confirmation)
  ├── ExecutionEngine.run()      (100ms trade loop)
  └── PriceBroadcaster.run()     (WS bridge to browser)
```

---

### 2. `config.py` (114 lines) — Static Configuration

**Purpose:** Single source of truth for all paths, constants, API keys, and settings.

**Used by:** Every `.py` file via `from config import ...`.

**Notable outputs:**

- `BASE_DIR` = `pump_terminal/` directory (auto-detected)
- `DATA_DIR` = `pump_terminal/data/`
- All CSV/JSON file paths (all under `data/`)
- API endpoints and WebSocket URIs
- Default trade settings dict
- IPFS gateway pool
- `resolve_master_wallet_paths()` — returns candidate paths for master_wallets.json

---

### 3. `core/state.py` (670 lines) — Thread-Safe State Engine

**Purpose:** Central shared memory. Every thread reads/writes here. 20+ independent locks prevent resource contention.

**Key data structures:**

| Field | Type | Lock | Purpose |
|-------|------|------|---------|
| `current_mode` | str | `_mode_lock` | "monitor" or "execute" |
| `open_positions` | dict | `_positions_lock` | Active trades: mint → position dict |
| `backend_watchlist` | dict | `_watchlist_lock` | Tokens awaiting entry MC |
| `token_prices` | dict | `_prices_lock` | Mint → current market cap |
| `trade_settings` | dict | `_settings_lock` | Live trade config (live-editable) |
| `pending_metadata` | deque | `_meta_lock` | Queue for MetadataWorker |
| `seen_websites` | set | `_socials_lock` | Dedup table |
| `seen_twitters` | set | `_socials_lock` | Dedup table |
| `blacklisted_creators` | set | `_blacklist_lock` | Creator wallet blacklist |
| `blacklisted_mints` | set | `_blacklist_lock` | Mint address blacklist |
| `bundle_trades` | dict | `_bundle_trades_lock` | On-chain bundle detection |
| `jito_prefilter_clean` | set | `_jito_lock` | Mints that passed Jito check |
| `jito_prefilter_detected` | dict | `_jito_lock` | Mints with Jito MEV wallets found |
| `jito_prefilter_queued` | set | `_jito_lock` | Mints queued for Jito check |
| `removed_tokens` | deque | `_removed_lock` | Last 5000 pruned/removed tokens |
| `token_lifecycle` | dict | `_lifecycle_lock` | Full lifecycle event records |
| `pending_sigs` | dict | `_pending_sigs_lock` | TX sigs awaiting confirmation |
| `helius_keys` | list | `_helius_key_lock` | Key rotation pool |
| `monitor_mode_seen` | set | `_monitor_seen_lock` | Tokens logged in monitor mode |

**~100 public methods** — all acquire the appropriate lock. No lock is held across method calls (fine-grained).

---

### 4. `core/logger.py` (79 lines) — Stream Interceptor

**Purpose:** Captures stdout/stderr and redirects into a 200-entry in-memory ring buffer for the web UI to serve via `/api/logs`.

**Key components:**

| Class/Method | Purpose |
|-------------|---------|
| `LogBuffer` | `collections.deque(maxlen=200)` — stores recent log lines |
| `LogStreamInterceptor` | Replaces `sys.stdout`/`sys.stderr`, tees output to real terminal + buffer |
| `install()` | Call once at startup to activate interceptor |
| `log_buffer` | Module-level instance; web server calls `log_buffer.get_logs()` |

**Called by:** `main.py` Phase 1 — `install_logger()`

---

### 5. `core/audit_logger.py` (121 lines) — Non-blocking CSV Audit Writer

**Purpose:** Queue-based writer that captures every terminal log entry (FILTER, WATCH, MIGRATED, BUY, SELL, etc.) to `data/audit_log.csv` without ever blocking the main threads.

**Key components:**

| Component | Purpose |
|-----------|---------|
| `AuditLogger` | Singleton class with `queue.Queue(maxsize=20000)` |
| `_writer_loop()` | Daemon thread: drains queue every 0.5s or 50 rows |
| `_flush_batch(rows)` | Appends batch under write lock with `os.fsync()` |
| `audit_log(tag, symbol, mint, reason, detail)` | Global convenience function |

**CSV columns:** `timestamp_utc, tag, symbol, mint, reason, detail`

**Called by:** `pumpportal_stream.py`, `metadata_worker.py`, `execution_engine.py` — at every `print()` call that's a structured log event.

**Why it won't lag:** `queue.put_nowait()` is O(1) and zero-blocking. On overflow, drops oldest entries silently.

---

### 6. `storage/csv_manager.py` (154 lines) — High-Throughput CSV I/O

**Purpose:** Append-only file mutations with one lock per file target. Never blocks the ingestion pipeline.

**Methods:**

| Method | File | Lock | Called by |
|--------|------|------|-----------|
| `append_result(mint, symbol, ...)` | `newtokens-results.csv` | `_csv_lock` | `PumpPortalStream` |
| `append_trade(trade_data)` | `winners_losers.csv` | `_trades_lock` | `ExecutionEngine` |
| `append_filtered(mint, symbol, ...)` | `filtered-trades.csv` | `_filtered_lock` | `ExecutionEngine` |
| `append_removed(mint, symbol, ...)` | `removed_tokens.csv` | `_removed_lock` | `ExecutionEngine` |
| `write_trade_log(line)` | `trade-log.txt` | `_trade_log_lock` | `ExecutionEngine` |
| `save_token_log(rows)` | `token_log.csv` | `_token_log_lock` | Saver thread |
| `merge_blacklist_sources(rows)` | `combined_blacklist.csv` | `_csv_lock` | `main.py` |

All writes are append-only. No reads, no seeks — maximizes throughput.

---

### 7. `storage/json_manager.py` (80 lines) — Atomic JSON Persistence

**Purpose:** Load/save JSON state files using atomic write (temp file → rename) to prevent corruption.

**Methods:**

| Method | File | Purpose |
|--------|------|---------|
| `load_seen_socials()` | `seen_socials.json` | Returns (websites_set, twitters_set) |
| `save_seen_socials(websites, twitters)` | `seen_socials.json` | Atomic write every 60s |

---

### 8. `streams/base_stream.py` (132 lines) — Abstract WebSocket Base

**Purpose:** `ABC` providing auto-reconnect with exponential backoff, socket lifetime tracking, and graceful teardown.

**Abstract methods subclasses must implement:**

| Method | Purpose |
|--------|---------|
| `connect()` | Return a fresh `websockets.connect()` |
| `handle_message(msg)` | Parse one WS frame, update state |
| `on_reconnect()` | Re-subscribe after reconnection |
| `on_rate_limited()` | Handle 429 (rotate key, back off) |

**Built-in features:** 1s→60s exponential backoff, 5-minute socket rotation, `try/except` message loop with reconnection.

---

### 9. `streams/pumpportal_stream.py` (277 lines) — Token Ingestion Feed

**Purpose:** Connects to PumpPortal WebSocket, receives new token creation events, applies fast filters, enqueues passing tokens for MetadataWorker.

**Data flow:**

```
PumpPortal WS → handle_message()
                  │
                  ▼
            PumpPortalStream._filter_token(mint, symbol, data)
                  │
            ┌─────┴──────┐
            ▼             ▼
        [FILTER]      Fast filters pass
        (skip)            │
                          ▼
                    state.add_pending_metadata(item)
                    └──→ MetadataWorker picks it up
```

**Fast filters (in order):**

| Filter | Condition | Tag |
|--------|-----------|-----|
| Blacklisted mint | Mint in `state.blacklisted_mints` | `BLACKLIST_MINT` |
| Blacklisted creator | Creator in `state.blacklisted_creators` | `BLACKLIST_CREATOR` |
| Mayhem mode check | Identical symbol in recent tokens | `MAYHEM_MODE` |
| Initial buy check | First buyer bought < min threshold | `INITIAL_BUY_TOO_LOW` |
| Bundle detection | Creator funded by same wallet as recent token | `BUNDLE_SUSPECT` |
| Non-IPFS URI | URI doesn't start with `ipfs://` | `NON_IPFS_URI` |
| High SOL balance | Creator has high SOL | `HIGH_SOL_BALANCE` |

**Subscriptions sent on connect:** `subscribeNewToken`, `subscribeRaydiumMigration`

---

### 10. `streams/pumpdev_stream.py` (135 lines) — Low-Latency Price Feed

**Purpose:** Sub-100ms price feed via PumpDev.io WebSocket. Receives `create` (new token price) and `trade` (price update) events.

**Data flow:**

```
PumpDev WS → handle_message()
                  │
            ┌─────┴──────┐
            ▼             ▼
        create event    trade event
            │               │
            └───────┬───────┘
                    ▼
          state.update_price(mint, mc_usd)
                    │
                    ▼
          broadcaster.broadcast(mint, mc_usd)
                    └──→ Browser WebSocket (real-time)
```

**Dynamic subscription:** On reconnect or every 30s, resubscribes to all mints in `state.token_prices`.

---

### 11. `streams/helius_stream.py` (144 lines) — On-Chain TX Confirmation

**Purpose:** Subscribes to account updates for pending buy/sell signatures via Helius `accountSubscribe`. Confirms or fails transactions.

**Data flow:**

```
Helius WS ← subscription for pending sig accounts
    │
    ▼ (notification received)
handle_message()
    │
    ├── BUY confirmed → state.confirm_trade(mint, sig)
    │   └──→ execution_engine.handle_tx_result(mint, "BUY", "confirm", sig)
    │
    └── SELL confirmed → mark position closed
        └──→ execution_engine.handle_tx_result(mint, "SELL", "confirm", sig)
```

**Key rotation:** On 429 or connection error, rotates to next Helius API key from the pool.

---

### 12. `services/metadata_worker.py` (309 lines) — Metadata Validation Pool

**Purpose:** 2-thread pool consuming from `state.pending_metadata`. Fetches IPFS metadata, validates social links, cross-references, and website content checks.

**Validation pipeline (`_check_token_metadata`):**

| Step | Check | Return if fails |
|------|-------|-----------------|
| 1 | Fetch IPFS metadata (multi-gateway) | `META_FETCH_FAILED` |
| 2 | Twitter link is a tweet (not profile) | `TWEET_LINK` |
| 3 | Social requirement mode (any/both/website_only/twitter_only/bare_website) | `SOCIAL_REQ_FAILED` |
| 4 | Bare domain requirement (no path in URL) | `PATH_IN_URL` |
| 5 | Website title matches coin name/symbol | `CROSS_REF_FAILED` |
| 6 | x.com username matches website domain | `CROSS_REF_FAILED` |
| 7 | **Website content: references pump.fun OR mint address** | **`NO_PUMPFUN_OR_MINT`** |
| 8 | x.com username matches coin name (no website) | `X_REF_FAILED` |

**Watchlist entry (`_add_to_watchlist`):**

```
_all_validations_pass
    │
    ├── TTL eviction (remove stale entries >600s)
    ├── Creator spam check (max 3 per creator)
    ├── Fetch social links from IPFS metadata
    ├── Duplicate social URL check
    ├── Register social URLs as seen
    ├── state.set_watchlist_entry()
    ├── log_token_event("WATCH", status="WATCHING")
    └── state.jito_prefilter.queue_check(mint, symbol)  ← Jito prefilter
```

---

### 13. `services/execution_engine.py` (901 lines) — High-Frequency Trade Processor

**Purpose:** 100ms decision loop. Evaluates entry/exit conditions for every token. Dispatches buy/sell orders.

**Key methods:**

| Method | Purpose | Runs |
|--------|---------|------|
| `run()` | Main async loop: ticks every 100ms | Auto-started |
| `_tick()` | One iteration: scan watchlist + positions | Every 100ms |
| `_check_entry(mint, mc_usd)` | Entry gate: MC ≥ entry_mc + Jito clean + buy delay | Every tick |
| `_handle_delayed_buy(mint, ...)` | Buy delay countdown + website scan + final gate | After delay expires |
| `_check_exit(mint, mc_usd)` | Exit gate: trailing stop + target + crash detection | Every tick |
| `execute_buy(mint, symbol, mc_usd)` | Fire buy API call via PumpPortal | Thread (non-blocking) |
| `execute_sell(mint, mc_usd, reason)` | Fire sell API call | Thread (non-blocking) |
| `handle_tx_result(mint, type, status, sig)` | Handle Helius TX confirmation | Callback from HeliusStream |
| `_try_close(mint, mc_usd, reason)` | Unify sell path (remove + log + CSV) | Various exit conditions |
| `_get_api_error(result)` | Parse PumpPortal API error messages | After buy/sell |

**Entry gate flow:**

```
_check_entry(mint, mc_usd)
    │
    ├── mode == "monitor" → log + return
    ├── !is_jito_clean(mint) → wait for prefilter (or was already removed)
    ├── buy_pending → skip
    ├── buy_cooldown → skip
    ├── has_position → skip
    │
    ├── buy_delay > 0 → set buy_pending + delay timer → return
    │
    └── ALL PASS → execute_buy() in daemon thread
```

**Exit gate flow:**

```
_check_exit(mint, mc_usd)
    │
    ├── pos is None or closing → return
    ├── mc_confirmed is None → return (not yet confirmed)
    ├── sell_retry_after → return (rate limited)
    │
    ├── jito_detected → _try_close(reason="JITO_BUNDLE") ← emergency sell
    │
    ├── mc_usd < stop_mc → _try_close(reason="STOP_LOSS")
    ├── mc_usd >= target_mc → _try_close(reason="TARGET_HIT")
    ├── migrated + mc_usd < stop_mc → _try_close(reason="MIGRATED_STOP")
    │
    └── crash detection → _try_close(reason="CRASH") + blacklist creator
```

---

### 14. `services/jito_worker.py` (344 lines) — Jito MEV Prefilter

**Purpose:** Pre-buy filter that checks each newly-watchlisted token's creation transaction for Jito MEV wallet participation.

**Architecture:**

```
Token enters [WATCH]
    │
    ├── MetadataWorker._add_to_watchlist()
    │   └── state.jito_prefilter.queue_check(mint, symbol)
    │           │
    │           ▼ (daemon thread, drains queue)
    │
    └── JitoPrefilter._process(item)
            │
            ├── Wait 2s for tx to be queryable
            ├── getSignaturesForAddress → oldest sig
            ├── getTransaction → full tx data
            ├── _extract_addresses(tx) → all wallets
            ├── Cross-reference JITO_WALLETS (8 known MEV wallets)
            │
            ├── MATCH → state.mark_jito_detected(mint, wallets)
            │           state.pop_watchlist(mint)
            │           audit_log("JITO_BUNDLE", ...)
            │
            └── CLEAN → state.mark_jito_clean(mint)
```

**Not dead code — this is the active Jito path.** Created by `ExecutionEngine.__init__()`, started immediately. Accessed by `MetadataWorker` through `state.jito_prefilter`.

**Known Jito MEV wallets checked:**

```python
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
```

---

### 15. `services/web_server.py` (355 lines) — HTTP API + Static Server

**Purpose:** Serves the front-end static files and provides 18+ JSON API endpoints.

**Key classes:**

| Class | Purpose |
|-------|---------|
| `ProxyHandler(SimpleHTTPRequestHandler)` | Routes requests: API vs static |
| `WebServer` | Configures and starts ThreadingHTTPServer |

**Static serving:** `do_GET()` checks if path starts with `/api/` — if not, falls through to `SimpleHTTPRequestHandler.do_GET()` which serves files from `static/` directory (via `os.chdir` to `STATIC_DIR`).

---

### 16. `services/price_broadcaster.py` (86 lines) — WS Broadcast Server

**Purpose:** Async WebSocket server on `127.0.0.1:8081/ws` that pushes price updates from `PumpDevStream` directly to browser clients in real time.

**Data flow:**

```
PumpDevStream.handle_message()
    └── state.update_price(mint, mc)
        └── broadcaster.broadcast(mint, mc_usd)
                │ (fire-and-forget, asyncio.create_task)
                ▼
            _send_all(message)
                ▼ (per connected WS client)
            websocket.send(json)
```

**Browser connects to** `ws://127.0.0.1:8081/ws`

---

## Module Deep-Dive (JavaScript)

All 12 JS modules are ES modules loaded via `<script type="module" src="js/main.js">` in `index.html`.

### Import Chain (acyclic)

```
main.js
  ├── console.js → config.js, state.js
  ├── settings.js → config.js, state.js, api.js
  ├── session.js → config.js, state.js, ui.js, api.js
  ├── sidebar.js → state.js, config.js, ui.js
  ├── tokens.js → state.js, config.js, ui.js, session.js, api.js, profit.js, sidebar.js
  ├── profit.js → state.js, config.js, ui.js, session.js, api.js
  └── wallet.js → state.js, api.js, ui.js, tokens.js
```

### 1. `main.js` (83 lines) — Entry Point

**Exports:** `startApp()`

**Init sequence (8 steps):**

```js
startApp():
  1. initConsole()              // Capture console.log for in-page display
  2. initSettingsPanel()        // Bind settings UI controls
  3. initTabSwitching()         // .tab-btn click handlers (Removed tab works)
  4. loadSession() + restoreSettings() + loadMeterConfigs() + loadTokenLog()
                                // Load persisted state from localStorage
  5. initWebSocket()            // Connect to PumpPortal WS for new tokens
  6. initPriceBroadcast()       // Connect to backend WS for real-time prices
  7. fetchSettings() + syncRemovedTokens() // Periodic API polls
  8. startPolling()             // Start main render loop (600ms interval)

Recurring timers:
  pollTimer (600ms)             // fetchAndUpdateToken() for each active token
  settingsTimer (3s)            // fetchSettings() from backend
  removedTimer (5s)             // syncRemovedTokens() from backend
  walletTimer (15s)             // syncWallet() positions
```

### 2. `config.js` (65 lines) — Constants

**Exports:** `API_BASE`, `WS_URI`, `BROADCAST_WS_URI`, `PRICE_RANGES`, `POLL_INTERVAL`, `WS_RECONNECT_DELAY`, `MIN_SOL_BALANCE`, `MAX_LOG_LINES`, `TOKEN_LOG_COLS`, `METER_CONFIGS`, `DEFAULT_TRADE_SETTINGS`, `TRADE_SIZE_STEP`, `TRADE_SIZE_MIN`, `TRADE_SIZE_MAX`

### 3. `state.js` (108 lines) — Shared Front-end State

**Exports:**

| Export | Type | Purpose |
|--------|------|---------|
| `tokens` | `Map` | Mint → token data (prices, milestones, lifecycle) |
| `removedTokensList` | `Array` | Pruned/removed tokens for UI |
| `migratedList` | `Set` | Raydium-migrated tokens |
| `watchlistMints` | `Set` | Current watchlist mints |
| `positions` | `Array` | Open positions |
| `settingsCache` | `Object` | Current trade settings |
| `tokenLog` | `Array` | Lifecycle log entries |
| `meterConfigs` | `Array` | Profitability meter definitions |
| `setTokens()`, `getToken()`, `addToken()`, `setTokenMilestone()` | Mutators |
| `loadSession()`, `saveSession()`, `loadTokenLog()`, `saveTokenLog()` | Persistence |
| `loadMeterConfigs()`, `saveMeterConfigs()` | Meter persistence |

### 4. `ui.js` (87 lines) — Formatting Helpers

**Exports:** `formatPrice()`, `formatSol()`, `formatTime()`, `copyToClipboard()`, `downloadBlob()`, `downloadCsv()`, `timeAgo()`, `getTimeSlot()`, `getColorForChange()`, `animateFlash()`, `shortenAddress()`

### 5. `console.js` (70 lines) — In-page Console

**Exports:** `initConsole()`, `consoleEntries`

Intercepts `console.log/warn/error` and renders in `#console-output` div. Also polls `/api/logs` from backend for terminal output.

### 6. `api.js` (94 lines) — HTTP Fetch Wrappers

**Exports:**

| Function | Method | Endpoint |
|----------|--------|----------|
| `fetchSettings()` | GET | `/api/settings` |
| `updateSettings(settings)` | POST | `/api/settings` |
| `fetchPrices()` | GET | `/api/prices` |
| `fetchCoin(mint)` | GET | `/api/coin/<mint>` |
| `fetchPositions()` | GET | `/api/positions` |
| `fetchWatchlist()` | GET | `/api/watchlist` |
| `fetchMode()` | GET | `/api/mode` |
| `setMode(mode)` | POST | `/api/mode` |
| `fetchWallet()` | GET | `/api/wallet` |
| `postRemoved(data)` | POST | `/api/removed` |
| `fetchWalletMints(wallet)` | GET | `/api/wallet-mints/<wallet>` |
| `fetchSolPrice()` | GET | `/api/sol-price` |
| `fetchCoinMarketChart(mint)` | GET | `/api/coin-market-chart/<mint>` |
| `fetchRemovedTokens()` | GET | `/api/removed` |

### 7. `sidebar.js` (39 lines) — Price Bucket Sidebar

**Exports:** `renderSidebar(tokensMap)`

Renders token counts into MC buckets: `10k-20k`, `20k-50k`, `50k-250k`, `250k+`. Also renders total/max MC stats.

### 8. `settings.js` (163 lines) — Settings Panel

**Exports:** `initSettingsPanel()`, `restoreSettings()`

Binds all UI controls in the settings panel to `state.settingsCache`. Syncs to backend via `updateSettings()`.

### 9. `session.js` (123 lines) — Token Log + Session

**Exports:** `saveSession()`, `loadSession()`, `addTokenLogEntry()`, `renderTokenLog()`, `exportTokenLogCsv()`, `renderRemovedTokens()`

### 10. `tokens.js` (782 lines) — Core Token Engine

**Exports:** `initWebSocket()`, `initPriceBroadcast()`, `fetchAndUpdateToken()`, `removeToken()`, `renderTokens()`, `startPolling()`, `syncRemovedTokens()`, `pruneTokens()`, `TRADE_HISTORY`

**Key functions:**

| Function | Purpose |
|----------|---------|
| `initWebSocket()` | Connect to PumpPortal WS for `subscribeNewToken` |
| `initPriceBroadcast()` | Connect to backend WS bridge `ws://127.0.0.1:8081/ws` |
| `startPolling()` | Kick off 600ms render loop |
| `fetchAndUpdateToken(mint)` | Fetch price from API (or use WS price if fresh) |
| `_processTokenPrice(mint, mc_usd, price, fromWs)` | Apply milestones, trailing stop, flash, pruning |
| `removeToken(mint, reason)` | Remove + immediately add to removedTokensList |
| `renderTokens()` | Sort + render all tokens to DOM |
| `syncRemovedTokens()` | Fetch removed tokens from backend |
| `pruneTokens()` | Remove tokens that MC dropped below threshold |

**Price update priority:**

```
HTTP poll (600ms) ← fallback if WS hasn't pushed in 500ms
      ∧
      │
WS broadcast (real-time) ← primary: lastWsUpdate timestamp checked
      │                    skips HTTP fetch if WS < 500ms ago
      │
backend pumpdev.io → PriceBroadcaster → browser WS listener
```

**Milestones tracked:** 25k MC (threshold pass), 35k MC (graze), buy signal (entry MC crossed), trailing stop hit, target hit.

### 11. `wallet.js` (104 lines) — Wallet Position UI

**Exports:** `syncWallet()`

Fetches backend wallet data and open positions. Shows wallet balance, P&L per position, total P&L.

### 12. `profit.js` (231 lines) — Profitability Meter Grid

**Exports:** `renderProfitabilityMeters()`

8-programmable meter grid showing P&L performance across configurable MC slots. Slots are defined in `config.js` `METER_CONFIGS` and persisted to `localStorage` via `meterConfigs`.

---

## Data Flow Map

```
                         [ NETWORK / INGESTION LAYER ]
                                  │
        ┌─────────────────────────┼──────────────────────────────┐
        │                         ▼                              │
        │              [ streams/ — WS threads ]                  │
        │  pumpportal_stream    pumpdev_stream    helius_stream   │
        │  (token creation)     (price feed)      (TX confirm)    │
        │         │                  │                  │         │
        │         ▼                  │                  │         │
        │  state.add_pending_       │                  │         │
        │  metadata(item)           ▼                  │         │
        │         │          state.update_price         │         │
        │         │          (mint, mc_usd)             │         │
        │         │                  │                  │         │
        │         ▼                  ▼                  │         │
        │  ┌─────────────────────────┐                  │         │
        │  │  [ services/ ]          │                  │         │
        │  │  metadata_worker.py     │                  │         │
        │  │  (2-thread validation)  │                  │         │
        │  └───────────┬─────────────┘                  │         │
        │              │                                │         │
        │              ▼                                │         │
        │      state.set_watchlist_entry()              │         │
        │      state.jito_prefilter.queue_check()       │         │
        │              │                                │         │
        │              ▼                                │         │
        │      ┌────────────────┐                       │         │
        │      │ JitoPrefilter  │                       │         │
        │      │ (daemon, 2s)   │                       │         │
        │      ├── jito_clean   │──── allow buy ────────┤         │
        │      └── jito_detected│── pop_watchlist ──────┤         │
        │              │                                │         │
        │              ▼                                ▼         │
        │  ┌────────────────────────────────────────────────┐     │
        │  │       [ CORE — StateEngine ]                   │     │
        │  │  state.py (20+ locks, ~100 methods)            │     │
        │  │  Fields: watchlist, prices, positions,          │     │
        │  │  settings, blacklist, lifecycle, etc.           │     │
        │  └──────┬─────────────┬──────────────┬────────────┘     │
        │         │             │              │                  │
        │         │             ▼              │                  │
        │         │  ┌──────────────────┐      │                  │
        │         │  │ execution_engine │      │                  │
        │         │  │ (100ms tick)     │      │                  │
        │         │  │ _check_entry()   │      │                  │
        │         │  │ _check_exit()    │      │                  │
        │         │  └──────┬───────────┘      │                  │
        │         │         │                  │                  │
        │         │         ▼                  │                  │
        │         │  PumpPortal Trade API      │                  │
        │         │  (buy/sell via POST)       │                  │
        │         │         │                  │                  │
        │         │         ▼                  ▼                  │
        │         │  ┌──────────────────────────────────┐         │
        │         │  │ [ PERSISTENCE ]                   │         │
        │         │  │ csv_manager + json_manager        │         │
        │         │  │ + audit_logger                    │         │
        │         │  └──────────────────────────────────┘         │
        │         │                                                │
        │         ▼                                                │
        │  ┌──────────────────────────────────────────────────┐    │
        │  │ [ WEB SERVER + BROADCASTER ]                      │    │
        │  │ web_server.py (HTTP API → browser)                │    │
        │  │ price_broadcaster.py (WS bridge → browser)        │    │
        │  └──────────────────────────────────────────────────┘    │
```

---

## Threading Model

| Thread/Coroutine | Type | Interval | Role |
|-----------------|------|----------|------|
| **main()** | asyncio event loop | Forever | Orchestrates streams + engine |
| **ExecutionEngine tick** | asyncio loop | 100ms | Evaluate entry/exit for all tokens |
| **PumpPortalStream** | asyncio WS | Constant | Ingests new tokens |
| **PumpDevStream** | asyncio WS | Constant | Price feed |
| **HeliusStream** | asyncio WS | Constant | TX confirmation |
| **PriceBroadcaster** | asyncio WS | Constant | Push prices to browser |
| **HTTP Server** | thread (daemon) | Forever | Serves front-end + API |
| **MetadataWorker x2** | threads (daemon) | Polling | IPFS fetch + validation |
| **JitoPrefilter** | thread (daemon) | Queue drain | Check creation tx for MEV wallets |
| **AuditLogger writer** | thread (daemon) | 0.5s / 50 rows | Flush audit CSV |
| **Social saver** | thread (daemon) | 60s | Persist dedup table |
| **Token log saver** | thread (daemon) | 3s | Flush lifecycle CSV |
| **Terminal key listener** | thread (daemon) | 50ms | M/E/T/+/- input |
| **execute_buy** | thread (daemon, per trade) | One-shot | Fire buy API call |
| **execute_sell** | thread (daemon, per trade) | One-shot | Fire sell API call |
| **Website scanner** | thread (daemon, per delay) | One-shot | Scan token website during buy delay |

**Total: ~15 concurrent threads + 5 asyncio tasks**

---

## WebSocket Architecture

Three WebSocket connections work together:

```
1. PUMPPORTAL WS (browser → pumpportal.fun)
   Purpose: Receive new token creation events
   Subscribes: subscribeNewToken, subscribeRaydiumMigration
   Owner: browser (main.js → initWebSocket())
   Data: token creation payloads → render immediately

2. PUMPDEV WS (backend → pumpdev.io)
   Purpose: Receive price updates for active tokens
   Subscribes: subscribeTokenTrade for all active mints
   Owner: PumpDevStream (Python backend)
   Data: price updates → state.update_price() → PriceBroadcaster

3. PRICE BROADCAST (browser ← backend, ws://127.0.0.1:8081/ws)
   Purpose: Push real-time prices from backend to browser
   Owner: PriceBroadcaster (Python) + initPriceBroadcast() (browser)
   Data: {"type":"price_update","mint":"...","usd_market_cap":12345}
   Latency: 5-50ms (vs 600ms-1s with polling)

4. HELIUS WS (backend → mainnet.helius-rpc.com)
   Purpose: Subscribe to account updates for pending trade signatures
   Subscribes: accountSubscribe for active sigs
   Owner: HeliusStream (Python backend)
   Data: TX confirmations → handle_tx_result()
```

---

## API Endpoint Reference

All endpoints served by `web_server.py` on `http://localhost:8080`.

| Endpoint | Method | Response | Purpose |
|----------|--------|----------|---------|
| `/api/mode` | GET | `{"mode":"monitor"\|"execute"}` | Current mode |
| `/api/mode` | POST | `{"status":"ok"}` | Change mode (form `mode=execute`) |
| `/api/settings` | GET | `{...all settings...}` | Current trading settings |
| `/api/settings` | POST | `{"status":"ok"}` | Update settings (JSON body) |
| `/api/prices` | GET | `{mint: mc_usd, ...}` | All token prices |
| `/api/coin/<mint>` | GET | `{"mint":"...","usd_market_cap":...,...}` | Single token price |
| `/api/positions` | GET | `[{mint, symbol, mc, peak, ...}, ...]` | Open positions |
| `/api/positions` | POST | `{"status":"ok"}` | `action=sell_all` |
| `/api/watchlist` | GET | `{mint: {symbol, mc, ...}, ...}` | Current watchlist |
| `/api/wallet` | GET | `{balance, positions: [...]}` | Wallet data from PumpPortal |
| `/api/wallet-mints/<wallet>` | GET | `[mint, ...]` | Tokens held by a wallet |
| `/api/removed` | GET | `[{mint, symbol, reason, ...}, ...]` | Removed/pruned tokens |
| `/api/removed` | POST | `{"status":"ok"}` | Add removed token |
| `/api/clear-watchlist` | POST | `{"status":"success"}` | Clear all watchlist entries |
| `/api/logs` | GET | `[log_line, ...]` | Last 200 console log lines |
| `/api/sol-price` | GET | `{"sol_price": 123.45}` | Current SOL/USD |
| `/api/coin-market-chart/<mint>` | GET | `[{prices: [[ts, price]], ...}]` | Price history |
| `/` (static) | GET | `index.html` | Front-end dashboard |

---

## Settings Reference

Settings are live-editable from the front-end and persisted in `StateEngine`. All changes take effect on the next 100ms tick.

| Setting | Type | Default | Description |
|---------|------|---------|-------------|
| `entry_mc_usd` | number | 25,000 | MC at which auto-buy triggers |
| `target_mc_usd` | number | 0 | 0 = trailing stop only |
| `target_profit_pct` | number | 0 | Profit target as % |
| `stop_loss_pct` | number | 30 | Trailing stop drawdown % |
| `trail_after_tp_pct` | number | 0 | Re-trail this % after TP hit |
| `buy_amount_sol` | number | 0.007 | Buy size in SOL |
| `buy_delay_seconds` | number | 0 | Seconds before auto-buy |
| `sell_parallel` | number | 3 | Max parallel sell orders |
| `jito_tip_sol` | number | 0.00001 | Jito MEV tip |
| `priority_fee_sol` | number | 0.0 | Priority fee |
| `social_requirement` | string | "any" | Filter mode: `any`, `both`, `website_only`, `twitter_only`, `bare_website` |

---

## Feature Playbook

### Feature A: New Trading Strategy Parameter (e.g. volume spike filter)

1. **`config.py`**: Add constant `VOLUME_SPIKE_MULTIPLIER = 2.5`
2. **`core/state.py`**: Add method `update_volume_metric(mint, current_volume)` and a storage dict with lock
3. **`streams/pumpportal_stream.py`**: Parse volume from WS payload, call `update_volume_metric()`
4. **`services/execution_engine.py`**: In `_check_entry()`, evaluate volume spike before allowing buy

### Feature B: New CSV Export Target (e.g. slippage analytics)

1. **`config.py`**: Add `SLIPPAGE_CSV = os.path.join(DATA_DIR, "slippage.csv")`
2. **`storage/csv_manager.py`**: Add method `log_slippage_analytics(mint, expected, actual)` with a new dedicated lock
3. **`services/execution_engine.py`**: Call `csv.log_slippage_analytics()` in `handle_tx_result()` when trade confirms

### Feature C: New Front-End API Endpoint (e.g. clear watchlist)

1. **`core/state.py`**: Add `flush_watchlist()` method with lock
2. **`services/web_server.py`**: Map `POST /api/clear-watchlist` to `state.flush_watchlist()`
3. **`static/js/api.js`**: Add `fetchClearWatchlist()` function
4. **`static/js/settings.js`** or **`static/js/tokens.js`**: Wire a UI button to call it

### Feature D: New JS Module (e.g. advanced charting)

1. Create `static/js/chart.js`
2. Use ES module imports: `import { state, tokens } from "./state.js"`
3. Export initialization function: `export function initCharts() { ... }`
4. In `static/js/main.js`: `import { initCharts } from "./chart.js"`, call in startup
5. Add HTML container in `static/index.html`

### Feature E: Integrating a Python Script (e.g. Jito-Bundle-Detection.py)

1. Create new file in `services/` following the patterns in `jito_worker.py`
2. Use `queue.Queue` for non-blocking operation, daemon thread for background work
3. Access state via `state` object — never create a second StateEngine
4. Wire into execution flow at the appropriate gate (e.g., `_check_entry()` for pre-buy, `_check_exit()` for post-buy)
5. No changes needed in `main.py` if the service creates itself (like `JitoPrefilter` in `ExecutionEngine.__init__()`)

---

## Jito Details — Which Code is Live

Two Jito code paths were implemented at different times. Only the **prefilter** is active:

| Code | File | Active? | What it does |
|------|------|---------|-------------|
| `JitoPrefilter` class | `services/jito_worker.py` | **✅ Active** | Checks creation tx when token enters `[WATCH]`. If Jito wallet found → removes immediately. Created by `ExecutionEngine.__init__()` |
| Post-buy fields (`jito_pending`, `jito_detected`) | `core/state.py` lines 562-603 | ❌ Dead (fields never initialized) | Legacy code from original post-buy design; fields `jito_pending`/`jito_detected` were renamed but these accessor methods still reference the old field names. Would raise `AttributeError` at runtime. |
| `jito_prefilter.py` | `services/jito_prefilter.py` | ❌ Dead (not imported) | Orphaned duplicate — same logic as `jito_worker.py` but never imported |

---

*Last updated: January 2025*
