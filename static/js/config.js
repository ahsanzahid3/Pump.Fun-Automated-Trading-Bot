/**
 * config.js — All constants, defaults, and configuration values.
 * Every endpoint is resolved at runtime from GET /api/config, so nothing here
 * is hardcoded to a host or port.
 */

async function loadRuntimeConfig() {
  try {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 2000);
    const res = await fetch("/api/config", { cache: "no-store", signal: controller.signal });
    clearTimeout(timer);
    if (res.ok) return await res.json();
  } catch (e) {
    /* fall back to the page's own origin */
  }
  return {};
}

const runtime = await loadRuntimeConfig();
const wsScheme = location.protocol === "https:" ? "wss://" : "ws://";

// The dashboard's own endpoints (/api/coin, /api/settings, ...) live on this
// origin; only the market data websocket points at the pumpapi host.
export const API_BASE         = location.origin;
export const API_URL          = API_BASE + "/api/coin/";
export const WS_URI           = runtime.wsUri || (wsScheme + location.host + "/data");
export const BROADCAST_WS_URI = runtime.broadcastWsUri || (wsScheme + location.hostname + ":8081/ws");

// Bounty-only mode caches new tokens and renders them only when a GO bounty is
// detected. It is off unless the backend says otherwise, so every new token shows.
export const BOUNTY_MODE      = runtime.bountyMode === true;

// ── Polling Intervals ────────────────────────────────────────────────────────
export const HOT_THRESHOLD  = 18_000;   // mc ≥ this → realtime hot-poll loop
export const HOT_POLL_MS    = 600;      // poll hot tokens every 600 ms
export const NORMAL_POLL_MS = 1_000;    // poll normal tokens every 1 s
export const BATCH_SIZE     = 3;        // concurrent fetch batch size
export const WALLET_REFRESH_MS = 30_000;
export const MODE_SYNC_MS      = 15_000;
export const BACKEND_LOG_MS    = 1_000;
export const POSITION_SYNC_MS  = 2_000;
export const REMOVED_SYNC_MS   = 5_000;
export const BOUNTY_POLL_MS    = 3_000; // poll for new bounty-linked tokens every 3s

// ── Price Range Definitions ──────────────────────────────────────────────────
export const PRICE_RANGES = [
    { label: "Under $3k",   min: 0,       max: 3_000,    color: "#ef4444", rgb: "239,68,68",   cls: "range-1" },
    { label: "$3k – $6k",   min: 3_000,   max: 6_000,    color: "#f97316", rgb: "249,115,22",  cls: "range-2" },
    { label: "$6k – $10k",  min: 6_000,   max: 10_000,   color: "#eab308", rgb: "234,179,8",   cls: "range-3" },
    { label: "$10k – $20k", min: 10_000,  max: 20_000,   color: "#22c55e", rgb: "34,197,94",   cls: "range-4" },
    { label: "$20k – $25k", min: 20_000,  max: 25_000,   color: "#06b6d4", rgb: "6,182,212",   cls: "range-5" },
    { label: "$25k – $35k", min: 25_000,  max: 35_000,   color: "#3b82f6", rgb: "59,130,246",  cls: "range-6" },
    { label: "$35k+",       min: 35_000,  max: Infinity, color: "#a78bfa", rgb: "167,139,250", cls: "range-7" },
];

// ── Time Slots (UTC+5) ──────────────────────────────────────────────────────
export const UTC5_OFFSET_MS = 18_000_000;
export const TIME_SLOTS = [
    "12am–3am", "3am–6am",  "6am–9am",  "9am–12pm",
    "12pm–3pm", "3pm–6pm",  "6pm–9pm",  "9pm–12am",
];

// ── Session / Log Storage Keys ───────────────────────────────────────────────
export const SESSION_KEY = "pumpfun_session_v2";
export const LOG_KEY     = "pumpfun_token_log_v2";
export const METERS_KEY  = "profitability_meters_v1";
export const CUTOFF_24H  = () => Date.now() - 86_400_000;

// ── Trading Defaults ─────────────────────────────────────────────────────────
export const DEFAULT_PRUNE = {
    dropThreshold: 2400,
    dropTimeout:   5,
    timeout5k:     120,
};

export const DEFAULT_EXEC = {
    entryMc:      25000,
    targetMc:     35000,
    stopLossPct:  30,
    profitPct:    0,
    trailAfterTp: 0,
    buyDelay:     0,
    buyAmountSol: 0.007,
    socialReq:    "any",
};

export const METER_COUNT = 8;
export const METER_DEFAULTS = [
    { entry: 25, exit: 35 },
    { entry: 20, exit: 30 },
    { entry: 30, exit: 45 },
    { entry: 15, exit: 25 },
    { entry: 40, exit: 65 },
    { entry: 50, exit: 80 },
    { entry: 10, exit: 20 },
    { entry: 60, exit: 100 },
];
