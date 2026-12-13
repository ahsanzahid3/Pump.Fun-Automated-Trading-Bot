#!/usr/bin/env python3
"""
config.py — Static Configuration, Path Trees, Constants & API Keys

Reads ALL configurable values from .env (loaded via dotenv.py).
Hardcoded fallbacks exist only for paths and structural constants
that don't belong in .env (file paths, column names, etc.).
"""

import os

# ── Bootstrap: load .env BEFORE any other config is evaluated ─────────────────
from dotenv import load_dotenv, env, env_int, env_float, env_list

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_load_dotenv_raw = load_dotenv(SCRIPT_DIR)  # noqa: F841 — sets PF_* env vars

# ── Project Root ─────────────────────────────────────────────────────────────
BASE_DIR = SCRIPT_DIR
DATA_DIR = os.path.join(BASE_DIR, "data")

# ── HTTP Server ──────────────────────────────────────────────────────────────
PORT = env_int("PORT", 8080)

# ── CSV Data File Paths ──────────────────────────────────────────────────────
CSV_FILE           = os.path.join(DATA_DIR, "newtokens-results.csv")
TRADES_CSV_FILE    = os.path.join(DATA_DIR, "winners_losers.csv")
TRADE_LOG_FILE     = os.path.join(DATA_DIR, "trade-log.txt")
FILTERED_CSV       = os.path.join(DATA_DIR, "filtered-trades.csv")
REMOVED_TOKENS_CSV = os.path.join(DATA_DIR, "removed_tokens.csv")
TOKEN_LOG_PATH     = os.path.join(DATA_DIR, "token_log.csv")
BLACKLIST_CSV      = os.path.join(DATA_DIR, "combined_blacklist.csv")

# ── Blacklist Source CSV Files (for merge on first run) ─────────────────
BLACKLIST_SOURCES = [
    os.path.join(DATA_DIR, "blacklist.csv"),
    os.path.join(DATA_DIR, "funded_wallets_by_master.csv"),
    os.path.join(DATA_DIR, "master_wallets.csv"),
]

# ── JSON State File Paths ────────────────────────────────────────────────────
SEEN_SOCIALS_PATH  = os.path.join(DATA_DIR, "seen_socials.json")

# ── Helius Keys File ─────────────────────────────────────────────────────────
HELIUS_KEYS_PATH   = os.path.join(DATA_DIR, "Helius.txt")

# ── WebSocket URIs ───────────────────────────────────────────────────────────
# PumpPortal WS: substitute the API key into the template
_PP_KEY = env("PUMPAPI_KEY", env("PUMPPORTAL_API_KEY", ""))
_PP_WS_TEMPLATE = env("PUMPPORTAL_WS_URI",
    "wss://pumpfun.dulyhired.com/data?api-key=__PUMPPORTAL_API_KEY__")
PUMPPORTAL_WS_URI = _PP_WS_TEMPLATE.replace("__PUMPPORTAL_API_KEY__", _PP_KEY)

PUMPDEV_WS_URI = env("PUMPDEV_WS_URI",
    "wss://pumpfun.dulyhired.com/data?api-key=__PUMPPORTAL_API_KEY__").replace("__PUMPPORTAL_API_KEY__", _PP_KEY)

_HELIUS_API_KEY = env("HELIUS_API_KEY", "")
_HELIUS_WSS_TEMPLATE = env("HELIUS_WSS_TEMPLATE",
    "wss://mainnet.helius-rpc.com/?api-key={key}")
_HELIUS_HTTP_TEMPLATE = env("HELIUS_HTTP_TEMPLATE",
    "https://mainnet.helius-rpc.com/?api-key={key}")

HELIUS_WSS_TEMPLATE  = _HELIUS_WSS_TEMPLATE
HELIUS_HTTP_TEMPLATE = _HELIUS_HTTP_TEMPLATE

# Build concrete Helius URLs (used as fallback if no Helius.txt is found)
HELIUS_DEFAULT_WSS  = _HELIUS_WSS_TEMPLATE.replace("{key}", _HELIUS_API_KEY)
HELIUS_DEFAULT_HTTP = _HELIUS_HTTP_TEMPLATE.replace("{key}", _HELIUS_API_KEY)

# Each Helius key in Helius.txt is used round-robin and capped at this many
# requests per second; a key that answers 429 is parked for 30s.
HELIUS_RPS = env_float("HELIUS_RPS", 5.0)

# ── Candles (15s bars, consumed by the renderer) ─────────────────────────────
CANDLES_DIR    = env("CANDLES_DIR", os.path.join(DATA_DIR, "candles"))
CANDLE_SECONDS = env_int("CANDLE_SECONDS", 15)

# ── API Base URLs ────────────────────────────────────────────────────────────
API_BASE         = env("API_BASE", "https://pumpfun.dulyhired.com/api/token?mint=")
BOUNTIES_ENABLED = env("BOUNTIES_ENABLED", "0") == "1"
# How long a cached price may be served before the proxy re-reads it. The trade
# stream is the live source; this is the HTTP fallback's freshness bound.
PRICE_REFRESH_SECONDS = env_int("PRICE_REFRESH_SECONDS", 3)
SOLANA_RPC       = env("SOLANA_RPC", "https://api.mainnet-beta.solana.com")
# ── SOL/USD price (Binance Spot, with a public-data mirror as fallback) ─────
SOL_PRICE_URLS   = env_list("SOL_PRICE_URLS", default=[
    "https://api.binance.com/api/v3/ticker/price?symbol=SOLUSDT",
    "https://data-api.binance.vision/api/v3/ticker/price?symbol=SOLUSDT",
])
SOL_PRICE_REFRESH_SECONDS = env_int("SOL_PRICE_REFRESH_SECONDS", 60)

# ── PumpPortal Trade API ─────────────────────────────────────────────────────
_PP_TRADE_URL_TEMPLATE = env("TRADE_URL",
    "https://pumpfun.dulyhired.com/api/trade?api-key=__PUMPPORTAL_API_KEY__")
TRADE_URL = _PP_TRADE_URL_TEMPLATE.replace("__PUMPPORTAL_API_KEY__", _PP_KEY)

# ── Browser-facing endpoints (served at /api/config) ────────────────────
PUBLIC_WS_URI   = env("PUBLIC_WS_URI", PUMPPORTAL_WS_URI.split("?")[0])
PUBLIC_API_BASE = env("PUBLIC_API_BASE", "https://pumpfun.dulyhired.com")
BROADCAST_WS_URI = env("BROADCAST_WS_URI", f"ws://127.0.0.1:{env_int('BROADCAST_PORT', 8081)}/ws")

# ── Wallet ───────────────────────────────────────────────────────────────────
WALLET_PUBKEY     = env("WALLET_PUBKEY", "")
WALLET_CACHE_TTL  = env_int("WALLET_CACHE_TTL", 30)

# ── Browser / HTTP Headers ───────────────────────────────────────────────────
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
}

# ── Pump.fun Thresholds ──────────────────────────────────────────────────────
PUMP_AMM_THRESHOLD = env_int("PUMP_AMM_THRESHOLD", 36_000)

# ── Trade / Filter Constants ─────────────────────────────────────────────────
WATCHLIST_TTL            = env_int("WATCHLIST_TTL", 600)
CREATOR_SPAM_LIMIT       = env_int("CREATOR_SPAM_LIMIT", 3)
CRASH_WINDOW_SECONDS     = env_int("CRASH_WINDOW_SECONDS", 10)
CRASH_FLOOR_MC           = env_int("CRASH_FLOOR_MC", 2400)
SELL_RATE_LIMIT_COOLDOWN = env_int("SELL_RATE_LIMIT_COOLDOWN", 35)

# ── Tokens Log CSV Columns ───────────────────────────────────────────────────
TOKEN_LOG_COLS = ["timestamp", "mint", "symbol", "creator", "stage",
                  "status", "reason", "detail", "mc_usd"]

# ── GO Bounties (pump.fun) ────────────────────────────────────────────────────
GO_BOUNTIES_PROGRAM = env("GO_BOUNTIES_PROGRAM", "")
PUMP_FUN_GO_API_TEMPLATES = env_list("PUMP_FUN_GO_API_TEMPLATES", default=[])

# ── IPFS Multi-Gateway Pool ──────────────────────────────────────────────────
IPFS_GATEWAYS = env_list("IPFS_GATEWAYS", default=[
    "https://gateway.pinata.cloud/ipfs/",
    "https://ipfs.io/ipfs/",
    "https://dweb.link/ipfs/",
])

# ── Default Trade Settings ───────────────────────────────────────────────────
DEFAULT_TRADE_SETTINGS = {
    "priority_fee_sol":  env_float("DEFAULT_PRIORITY_FEE_SOL", 0.0),
    "entry_mc_usd":       env_int("DEFAULT_ENTRY_MC_USD", 25000),
    "target_mc_usd":      env_int("DEFAULT_TARGET_MC_USD", 0),
    "target_profit_pct":  env_int("DEFAULT_TARGET_PROFIT_PCT", 0),
    "stop_loss_pct":      env_int("DEFAULT_STOP_LOSS_PCT", 30),
    "trail_after_tp_pct": env_int("DEFAULT_TRAIL_AFTER_TP_PCT", 0),
    "social_requirement": env("DEFAULT_SOCIAL_REQUIREMENT", "any"),
    "sell_parallel":      env_int("DEFAULT_SELL_PARALLEL", 3),
    "buy_delay_seconds":  env_int("DEFAULT_BUY_DELAY_SECONDS", 0),
    "buy_amount_sol":     env_float("DEFAULT_BUY_AMOUNT_SOL", 0.007),
}


# ── Required configuration ───────────────────────────────────────────────────
# Nothing secret lives in this file; it all comes from .env (see .env.example).
_REQUIRED_MISSING = [name for name, value in {"PUMPAPI_KEY": _PP_KEY}.items() if not value]
if _REQUIRED_MISSING:
    raise SystemExit(
        "Missing required .env values: " + ", ".join(_REQUIRED_MISSING)
        + "\nCopy .env.example to .env and fill them in."
    )
if not WALLET_PUBKEY:
    print("  [config] WALLET_PUBKEY is empty - balance display will be blank", flush=True)
if not _HELIUS_API_KEY:
    print("  [config] HELIUS_API_KEY is empty - falling back to data/Helius.txt", flush=True)
