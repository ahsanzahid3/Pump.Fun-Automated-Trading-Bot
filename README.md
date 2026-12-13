# Pump.fun Terminal

A local trading terminal for Pump.fun: it streams new tokens and trades, keeps a
live dashboard, records OHLC candles, and places **Lightning** trades through the
pumpapi at <https://pumpfun.dulyhired.com>.

This is also the **reference implementation** for that API — a working client you
can read to see how credentials, the data websocket, trade construction and the
fee model fit together. API docs: <https://pumpfun.dulyhired.com/docs/start>.

> **Custodial.** The app never sees a private key and does not sign anything. The
> API key you configure controls a funded hot wallet that the server signs from.
> Use a dedicated wallet with a small balance and treat the API key like a
> password. See [Getting API credentials](#getting-api-credentials).

## What it does

- Subscribes to the public data stream (new tokens, migrations, per-token trades)
  and to your wallet's confirmations.
- Filters and ranks tokens locally, records Dev/block-0 share and bundler
  clusters, and prunes dead tokens.
- Builds 15-second OHLC candles per token (continuity rule: every candle opens at
  the previous close) and serves them to the dashboard.
- Serves a local web dashboard (`http://localhost:8080`) with:
  - token table, price-range buckets, profitability meters, removed tokens
  - per-token candles with timeframes, volume, market-cap/price and USD/SOL modes
  - drawing tools (trend lines, rays, rectangles, text, ruler) saved per token
  - draggable entry / stop-loss / take-profit levels and an order ticket
  - multiple charts at once (tabs)
- Runs three modes: **Monitor** (watch only), **Manual** (you place every order),
  **Execute** (the strategy trades automatically).
- Places trades server-side (buy / sell a percentage) with **dry run by default**.

## Getting API credentials

Every request is authenticated with an API key and a wallet. You generate both in
one call — the service mints a fresh keypair and hands you back its API key.

1. Open <https://pumpfun.dulyhired.com/docs/start> and use the wallet generator,
   or call it directly:

   ```bash
   curl -s https://pumpfun.dulyhired.com/api/create-wallet
   ```

   The response contains:

   | field | use |
   |---|---|
   | `apiKey` | authenticates every request — goes in `.env` as `PUMPAPI_KEY` |
   | `walletPublicKey` | the wallet to fund — goes in `.env` as `WALLET_PUBKEY` |
   | `privateKey` | withdrawal authority — **store offline, never in this repo** |

2. **Fund `walletPublicKey` with SOL.** Trades spend from it; the platform fee is
   appended to each transaction. Start small — 0.05 SOL is plenty to test.

3. Put both values in `.env`:

   ```bash
   PUMPAPI_KEY=pp_...
   WALLET_PUBKEY=<base58 address>
   ```

4. Run the terminal in **Monitor** mode first (`M`), then **Manual**, and only
   then **Execute**.

### What the two keys can do

| Credential | Place trades | Withdraw funds |
|---|---|---|
| `apiKey` (`pp_…`) | yes | no |
| `privateKey` | yes | **yes** |

The API key is enough to run this terminal. You only need the private key to move
SOL *out* of the wallet. Treat them accordingly:

- Keep `privateKey` offline (hardware wallet, password manager). It is shown once.
- Never commit `.env`, and never paste either key into an issue or a log.
- If the API key leaks, the wallet can be traded to zero. Revocation is
  operator-side — there is no self-service rotate endpoint — so a leaked key means
  a new wallet and moving funds.

### Fees

Read them from `GET /api/status` (`localFeeBps`, `lightningFeeBps`) rather than
hardcoding a number. Your wallet's balance is at `GET /api/balance`. This terminal
uses the **Lightning** path, where the server signs and sends; the `Local` path
returns an unsigned transaction for you to sign yourself and is not used here.

## Requirements

- Python 3.10+
- An API key and funded wallet (above)
- Optional: one or more Helius endpoints for faster wallet confirmation and
  metadata (`data/Helius.txt`, one key or URL per line, or `HELIUS_API_KEY`)

## Setup

```bash
cd "Pump.fun Bot/pump_terminal"
python -m venv .venv && . .venv/Scripts/activate      # Windows
#                     && source .venv/bin/activate    # macOS / Linux
pip install -r requirements.txt
cp .env.example .env                                   # then fill in your values
```

## Configuration

`.env` holds every secret and every tunable. **Write keys without a prefix** —
`dotenv.py` loads them into the process as `PF_*`, and `config.py` reads them by
bare name. Writing `PF_PUMPAPI_KEY=` in `.env` produces `PF_PF_PUMPAPI_KEY` and
is silently ignored.

The ones that matter:

| Key in `.env` | Meaning | Default |
|---|---|---|
| `PUMPAPI_KEY` | your `pp_…` API key — **never commit** | — |
| `WALLET_PUBKEY` | the funded wallet address | — |
| `PORT` | dashboard port | `8080` |
| `BROADCAST_PORT` | internal broadcaster port | `8081` |
| `SOLANA_RPC` | fallback Solana RPC | `https://api.mainnet-beta.solana.com` |
| `HELIUS_RPS` | per-key request cap | `5` |
| `CANDLE_SECONDS` | candle width | `15` |
| `DEFAULT_BUY_AMOUNT_SOL` | default order size | `0.007` |
| `DEFAULT_STOP_LOSS_PCT` | default stop | `30` |
| `PUMP_AMM_THRESHOLD` | market cap that switches routing to `pump-amm` | `36000` |

`.env.example` documents every key the code reads, with its default in a comment.
Blank integers fall back to the code default; blank *strings* become `""`.

## Run

```bash
python main.py
```

The terminal starts the data streams, the execution loop, the broadcaster and the
HTTP server, then opens `http://localhost:8080`.

Keyboard: `M` monitor · `E` execute · `T` settings · `+/-` trade size.

## Layout

```
main.py              entry point; wires streams, services and the HTTP server
config.py            .env loading (PF_ prefix), paths, constants
dotenv.py            tiny .env parser used by config
core/                state engine, network helpers, logger, Helius pool, candles
streams/             pumpportal, pumpdev and Helius websocket clients
services/            web server, execution engine, broadcaster, metadata, bounties
storage/             CSV and JSON persistence helpers
data/                runtime output (gitignored): candles, CSVs, trade log
```

## Safety notes

- **Dry run by default.** Execute mode places real orders — switch deliberately.
- `data/` and `storage/` are runtime state and are gitignored, along with `.env`
  and `data/Helius.txt`. Check `git status` before your first commit.
- Mainnet only. There is no devnet endpoint, so testing costs real lamports.
