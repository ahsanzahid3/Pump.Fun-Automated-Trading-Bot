#!/usr/bin/env python3
"""
config.py — Static Configuration, Path Trees, Constants & API Keys
"""

import os

# ── Project Root ─────────────────────────────────────────────────────────────
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
BASE_DIR = SCRIPT_DIR
DATA_DIR = os.path.join(BASE_DIR, "data")

# ── HTTP Server ──────────────────────────────────────────────────────────────
PORT = 8080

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
PUMPPORTAL_WS_URI = (
    "wss://pumpportal.fun/api/data?"
    "f1a6mgv1emupcwub6cwq2mvfd9566p1k9h5pebttcdgjpe2pdrvpaybnamt6egu35dq62ttmexakjkbrehx4gyk58tk4gctm5dn5gn3q6tk44vk1b9wkgd27b5c6ybu36hvm6uhha4yku6h65atu6f526en33f0rq0vu76mex266e9rb5538njhedv5gwk79hbm4ckgddkkuf8"
)
PUMPDEV_WS_URI   = "wss://pumpdev.io/ws"
HELIUS_WSS_TEMPLATE  = "wss://mainnet.helius-rpc.com/?api-key={key}"
HELIUS_HTTP_TEMPLATE = "https://mainnet.helius-rpc.com/?api-key={key}"

# ── API Base URLs ────────────────────────────────────────────────────────────
API_BASE        = "https://frontend-api-v3.pump.fun/coins/"
SOLANA_RPC      = "https://api.mainnet-beta.solana.com"
COINGECKO_URL   = "https://api.coingecko.com/api/v3/simple/price?ids=solana&vs_currencies=usd"

# ── PumpPortal Trade API ─────────────────────────────────────────────────────
PUMPPORTAL_API_KEY = (
    "f1a6mgv1emupcwub6cwq2mvfd9566p1k9h5pebttcdgjpe2pdrvpaybnamt6egu35dq62ttmexakjkbrehx4gyk58tk4gctm5dn5gn3q6tk44vk1b9wkgd27b5c6ybu36hvm6uhha4yku6h65atu6f526en33f0rq0vu76mex266e9rb5538njhedv5gwk79hbm4ckgddkkuf8"
)
TRADE_URL = f"https://pumpportal.fun/api/trade?api-key={PUMPPORTAL_API_KEY}"

# ── Wallet ───────────────────────────────────────────────────────────────────
WALLET_PUBKEY    = "28qabwtqYugBcYf55Mr14x991ixW1CXmWWna8zZ4n9NB"
WALLET_CACHE_TTL = 30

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
PUMP_AMM_THRESHOLD = 36_000

# ── Trade / Filter Constants ─────────────────────────────────────────────────
WATCHLIST_TTL           = 600
CREATOR_SPAM_LIMIT      = 3
CRASH_WINDOW_SECONDS    = 10
CRASH_FLOOR_MC          = 2400
SELL_RATE_LIMIT_COOLDOWN = 35

# ── Tokens Log CSV Columns ───────────────────────────────────────────────────
TOKEN_LOG_COLS = ["timestamp", "mint", "symbol", "creator", "stage",
                  "status", "reason", "detail", "mc_usd"]

# ── IPFS Multi-Gateway Pool ──────────────────────────────────────────────────
IPFS_GATEWAYS = [
    "https://cloudflare-ipfs.com/ipfs/",
    "https://gateway.pinata.cloud/ipfs/",
    "https://ipfs.io/ipfs/",
]

# ── Master Wallet JSON Resolution ────────────────────────────────────────────
def resolve_master_wallet_paths():
    """Return list of candidate paths for master_wallets.json."""
    return [
        os.path.join(DATA_DIR, "master_wallets.json"),
    ]


# ── Default Trade Settings ───────────────────────────────────────────────────
DEFAULT_TRADE_SETTINGS = {
    "jito_tip_sol":       0.00001,
    "priority_fee_sol":   0.0,
    "entry_mc_usd":       25000,
    "target_mc_usd":      0,
    "target_profit_pct":  0,
    "stop_loss_pct":      30,
    "trail_after_tp_pct": 0,
    "social_requirement": "any",
    "sell_parallel":      3,
    "buy_delay_seconds":  0,
    "buy_amount_sol":     0.007,
}
