# Architecture

Pump.fun Terminal is a single-user desktop-style application: one Python process
that ingests market data, keeps state, records candles, exposes a local HTTP/WS
surface and places trades through the public Pump.fun API.

It is **not** the API server. The API (<https://pumpfun.dulyhired.com>) is a
separate, closed-source service that holds the signing wallet. This application
is a client of that API plus a local dashboard.

## 1. Process model

```
python main.py
├── asyncio loop (main thread)
│   ├── PumpPortalStream   \  market data over websockets
│   ├── PumpDevStream      /
│   └── HeliusStream       \  wallet confirmations + account changes
├── ExecutionEngine thread    100 ms decision loop (modes: monitor/manual/execute)
├── PriceBroadcaster thread   ws://127.0.0.1:8081/ws to the browser
└── WebServer thread          ThreadingHTTPServer on :8080 (keep-alive, 256 backlog)
```

`StateEngine` is the shared, lock-protected store. Streams write to it, services
read from it, the web layer serialises it.

## 2. Module map

| Module | Responsibility |
|---|---|
| `main.py` | wires everything, signal handling, opens the dashboard |
| `config.py` | `.env` loading (`PF_` prefix), paths, defaults, constants |
| `dotenv.py` | minimal `.env` parser (no external dependency) |
| `core/state.py` | tokens, filters, price buckets, dev/block-0 share, bundlers, positions, mode |
| `core/net.py` | TLS-safe `urlopen` (certifi), retries, JSON helpers |
| `core/helius_pool.py` | round-robin Helius endpoints, token bucket, cooldown on 429 |
| `core/candles.py` | 15 s OHLC store, continuity rule, CSV + `.live.json` writes |
| `core/logger.py` | log buffer surfaced in the dashboard console |
| `streams/pumpportal_stream.py` | new tokens + migrations (public stream) |
| `streams/pumpdev_stream.py` | per-token trades, terminal-side filtering |
| `streams/helius_stream.py` | wallet subscriptions, confirmation polling |
| `services/web_server.py` | HTTP routes, static files, mode switching, buy/sell |
| `services/execution_engine.py` | 100 ms loop, entry/exit rules, wallet balance |
| `services/price_broadcaster.py` | pushes price events to connected browsers |
| `services/metadata_worker.py` | token metadata fetch + cache (IPFS gateways) |
| `services/bounty_service.py` | optional bounty tracking |
| `storage/csv_manager.py`, `storage/json_manager.py` | persistence helpers |
| `scripts/repair_candles.py` | one-off maintenance for historical candles |

## 3. Data flow

```
PumpPortal WS ──creates/migrations──▶ StateEngine ──snapshot──▶ WebServer /api/state
PumpDev WS ─────per-token trades────▶ StateEngine ──prices───▶ PriceBroadcaster ─▶ browser
                                         │
                                         ├─▶ CandleStore (15 s bars, CSV)
                                         └─▶ ExecutionEngine (mode-dependent)
Helius WS ──wallet confirmations────▶ ExecutionEngine ──ledger──▶ storage/
```

The browser never talks to the market directly: everything is filtered and
normalised server-side, then served from the local process.

## 4. Streaming

- One websocket per stream, `logsSubscribe`/token subscriptions on the public
  API; reconnect with exponential backoff, and a 429 handler that cycles Helius
  keys.
- Message handling is defensive: unknown mints, non-SOL quote pairs, malformed
  frames and duplicate signatures are dropped before touching state.
- Trades update price, ATH, the current candle and the broadcaster in that order.

## 5. Candles

- Bucket size: **15 s**. File: `data/candles/<mint>.csv`
  (`t,o,h,l,c,v,dev_pct,block0_pct`), plus `<mint>.live.json` for the open bar.
- Rules: body = open..close, wicks = high/low, `high >= max(o,c)`,
  `low <= min(o,c)`, and **every candle opens at the previous close**; skipped
  buckets are written as flat candles.
- The dashboard aggregates 15 s bars to 15 s … 1 D client-side and repaints at
  most once per second.
- Historical files written before the rule existed can be normalised with
  `scripts/repair_candles.py` (idempotent, atomic per file).

## 6. Execution

- Three modes: `monitor` (no orders), `manual` (human places every order from the
  dashboard), `execute` (strategy entries fire automatically).
- The engine evaluates every 100 ms: entry when market cap crosses the configured
  threshold, exit on target / trailing stop, all bounded by `PF_MAX_SOL_PER_DAY`.
- The client sends intent to `/api/trade`; **the API signs** with the wallet its
  key controls. No private key ever exists in this repository.
- Dashboard trades are dry-run unless confirmed (`Buy now` asks first).

## 7. HTTP surface (local)

| Route | Purpose |
|---|---|
| `GET /` | dashboard (`static/index.html`) |
| `GET /api/state` | tokens, wallet, mode, settings, SOL price |
| `GET /api/config` | runtime config for the front-end (no secrets) |
| `GET /api/settings`, `POST /api/settings` | strategy/pruning settings |
| `GET /api/mode`, `POST /api/mode` | `monitor` / `manual` / `execute` |
| `GET /api/coin/<mint>` | cached metadata + live market data |
| `GET /api/candles?mint=&tf=` | OHLC bars (seconds timestamps) |
| `GET /api/meta?uri=` | metadata via IPFS gateway fallback |
| `GET /api/logs` | backend log tail for the console pane |
| `POST /api/trade`, `/api/execute-buy`, `/api/sell` | trade intents |
| `POST /api/removed` | prune bookkeeping |

Responses are JSON; errors use `{code, message, fix_hint}`. Static assets are
served with `no-store` so the dashboard never runs stale JS.

## 8. Front-end

- Plain ES modules, no build step: `static/js/{main,tokens,detail,ohlc,orders,
  drawings,lw,state,settings,wallet,profit,sidebar,session,api,ui,config}.js`.
- Charts: Lightweight Charts (`lw.js`) with candles + volume, timezone-aware
  axis, market-cap/price and USD/SOL modes, timeframes 15 s – 1 D.
- Drawings: renderer-style engine storing objects in chart coordinates and
  persisting per mint in `localStorage`.
- Order levels: draggable entry/SL/TP lines with a cTrader-style ticket; the
  entry line carries a cross that cancels a pending order or closes a position.
- Multiple charts are kept as tabs, each retaining its own timeframe and mode.

## 9. Persistence

```
data/newtokens-results.csv     every seen token
data/winners_losers.csv        realised outcomes
data/removed_tokens.csv        pruning log
data/trades / trade-log.txt    trade journal
data/candles/<mint>.csv        15 s OHLC
storage/*.json                 settings, session, wallet snapshot
```
All of it is git-ignored: it is runtime state and may contain wallet details.

## 10. Configuration

Everything is environment-driven (`PF_` prefix, `.env`): API base/key, stream
URIs, Helius endpoints, trade size, slippage, daily cap, port, pruning limits,
price-range buckets. No credential is ever hard-coded; `.env` and
`data/Helius.txt` are excluded from version control.

## 11. Failure handling

- Stream disconnect → backoff and resubscribe; the dashboard shows stream status.
- HTTP client errors → surfaced as `{code, message, fix_hint}` in the console.
- Slow upstream metadata → gateway fallback with a short TTL cache.
- A trade that fails leaves the local ledger untouched.

## 12. Relationship to the published client packages

The `pumpbot` packages (Python, TypeScript, Rust, MCP) are thin API clients for
the same public contract. They do not contain this application's code, and this
application does not depend on them. The dashboard is the reference UI; the
packages are headless tooling for agents and scripts.
