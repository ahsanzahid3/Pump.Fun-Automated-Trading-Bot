# Pump.fun Terminal — Modular Architecture

Refactored from a 3,500-line monolithic `server.py` into a decoupled, multi-threaded, asynchronous infrastructure.

## System Architecture

```
pump_terminal/
├── main.py                   # Bootstrapper, Orchestrator & Signal Handler
├── config.py                 # Static Configuration, Paths, Constants & API Keys
├── __init__.py
│
├── core/
│   ├── __init__.py
│   ├── state.py              # Thread-Safe Shared In-Memory State Engine
│   └── logger.py             # stdout/stderr Interceptor → Web UI Log Buffer
│
├── storage/
│   ├── __init__.py
│   ├── csv_manager.py        # High-Throughput Append-Only CSV I/O
│   └── json_manager.py       # Atomic JSON State Persistence
│
├── streams/
│   ├── __init__.py
│   ├── base_stream.py        # Abstract Base Class for Resilient WS Clients
│   ├── pumpportal_stream.py  # Token Ingestion & Fast Filter Feed
│   ├── pumpdev_stream.py     # Sub-100ms High-Frequency Price Feed
│   └── helius_stream.py      # On-Chain TX Confirmation Feed
│
└── services/
    ├── __init__.py
    ├── web_server.py         # Native HTTP API Framework
    ├── metadata_worker.py    # Multi-Threaded IPFS/Domain Validation Pool
    └── execution_engine.py   # 100ms Decision, Risk & Order Loop
```

## How to Run

```bash
cd pump_terminal
python main.py
```

Or from the parent directory:

```bash
python pump_terminal/main.py
```

## Data Flow

```
  [PUMPPORTAL WS] ──► [PumpPortalStream] ──► [state.pending_metadata (deque)]
                                                      │
                                                      ▼
                                             [MetadataWorker Pool]
                                               (IPFS fetch + social validation)
                                                      │
                                                      ▼
                                             [state.backend_watchlist]
                                                      │
  [PUMPDEV WS] ──► [PumpDevStream] ──► [state.token_prices] ──► [ExecutionEngine]
                                                                   (100ms loop)
                                                      │
                                                      ▼
                                             [Buy/Sell via PumpPortal API]
                                                      │
                                                      ▼
  [HELIUS WS] ──► [HeliusStream] ◄── [state.pending_sigs] ◄── [ExecutionEngine]
                                                      │
                                          (TX confirmation callback)
```

## Module Responsibilities

### `config.py` — Configuration Hub
All hardcoded values, file paths, API endpoints, constants, and threshold values. Single source of truth — no other module defines its own constants.

### `core/state.py` — Thread-Safe State Engine
Central synchronization with `threading.Lock` per domain. 40+ methods covering: mode, positions, prices, watchlist, metadata queue, blacklist, crash tracking, bundle detection, social dedup, master wallet filter, Helius key rotation, wallet cache, pending TXs, token lifecycle tracking.

### `core/logger.py` — Log Interception
Captures `stdout`/`stderr` into a bounded deque accessible via `/api/backend-logs` endpoint. Thread-safe with sequential log IDs for delta-polling from the web UI.

### `storage/csv_manager.py` — CSV I/O
Thread-safe append operations for: new tokens, winners/losers, filtered trades, removed tokens, blacklist, trade log, and token lifecycle CSV. Each has its own lock to prevent contention.

### `storage/json_manager.py` — JSON Persistence
Atomic writes via temp-file + `os.replace()` to prevent corruption. Manages seen social URLs. Generic `load_json`/`save_json` helpers for extensibility.

### `streams/base_stream.py` — Resilient WS Client
Abstract base class with exponential backoff (2s→60s), socket lifetime tracking, message counting, and graceful `request_stop()`. All stream handlers inherit and only implement `ws_uri`, `on_connected()`, and `handle_message()`.

### `streams/pumpportal_stream.py` — Token Feed
The ONLY feed carrying `is_mayhem_mode` and `initialBuy` fields. Applies fast filters (mayhem mode, >450M buys, Jito bundle, non-IPFS URI, >10 SOL). Queues passing tokens for metadata validation. Tracks migration events.

### `streams/pumpdev_stream.py` — Price Feed
Sub-100ms market cap updates. Maintains dynamic token subscriptions via a `mints_to_subscribe` queue driven by the HTTP proxy. On reconnect, re-subscribes to all watched/positioned tokens.

### `streams/helius_stream.py` — TX Confirmation
`accountSubscribe` to wallet address, resolving pending signatures via `getSignatureStatuses`. 90-second stale TX timeout with position restoration logic for failed sells.

### `services/metadata_worker.py` — Validation Pool
2+ worker threads pulling from `state.pending_metadata`. Validates: IPFS metadata fetch, social requirement (any/bare_website/website_only/twitter_only/both), URL cross-references, domain-vs-x.com matching. Creator-spam guard (max 3 tokens per creator).

### `services/execution_engine.py` — Trade Processor
100ms decision loop: entry MC check, delayed buys with website scanning, trailing stop/target sell, crash detection→auto-blacklist, pre-warm connection. Parallel sell execution with pool fallback (`pump`→`pump-amm`→`auto`). TX failure handling with position restoration.

### `services/web_server.py` — HTTP API
`ThreadingHTTPServer` with `SimpleHTTPRequestHandler`. API endpoints:
- `GET /api/mode`, `POST /api/mode` — read/switch Monitor/Execute
- `GET /api/settings`, `POST /api/settings` — trade config
- `GET /api/positions`, `GET /api/wallet` — positions + PnL
- `POST /api/execute-buy`, `/api/execute-sell`, `/api/execute-sell-all`
- `GET /api/backend-logs`, `GET /api/token-log`, `GET /api/removed`
- `GET /api/coin/<mint>` — proxy to pump.fun API + cache
- `POST /api/log-trade` — winners_losers.csv
- `POST /api/validate-metadata` — on-demand URL validation
- Static file serving from parent directory

### `main.py` — Orchestrator
Phase 1: UTF-8 fix, logger install, StateEngine creation.
Phase 2: Load Helius keys, master wallets, blacklist CSVs, seen socials, SOL price.
Phase 3: Launch metadata workers, key listener, periodic savers.
Phase 4: Threaed HTTP server, browser open, concurrent stream coroutines.

## Adding New Features

### New Trading Strategy Parameter
1. **config.py** — Add static threshold (e.g., `VOLUME_SPIKE_MULTIPLIER = 2.5`)
2. **core/state.py** — Add thread-safe `update_volume_metric()` method
3. **streams/** — Parse new metric in the relevant stream, call state method
4. **services/execution_engine.py** — Evaluate in `_tick()`

### New Log Export Target
1. **config.py** — Declare filepath
2. **storage/csv_manager.py** — Add dedicated logging method with its own lock
3. **services/execution_engine.py** — Call new method from TX callbacks

### New API Endpoint
1. **core/state.py** — Add atomic method (e.g., `flush_watchlist()`)
2. **services/web_server.py** — Map new path in `do_GET`/`do_POST`
3. **Front-end** — Wire UI component to new endpoint

## Size Comparison

| Metric | Monolithic `server.py` | Modular `pump_terminal/` |
|--------|----------------------|-------------------------|
| Lines of code | ~3,500 | ~3,000 (across 18 files) |
| Single-file complexity | 1 file, all concerns | 5 directories, clean separation |
| Import errors (background browser 404s) | Intermittent | Resolved via explicit routing |
| Feature addition cost | High (needle in haystack) | Low (plug into right module) |
