/**
 * tokens.js — Token lifecycle management.
 *
 * Responsibilities:
 *   - WebSocket ingestion (initWebSocket)
 *   - Token row rendering & UI updates (renderToken, updateTokenUI)
 *   - Price polling loops (pollHotTokens, pollNormalTokens)
 *   - Pruning logic (checkPruning)
 *   - Manual & auto-execute buy/sell (triggerBuy, triggerSell)
 *   - Removed tokens sync
 *   - Token sorting & filtering
 *   - Clipboards, export, panic buttons
 */

import { state } from "./state.js";
import {
    API_URL, WS_URI, BROADCAST_WS_URI, HOT_THRESHOLD, HOT_POLL_MS, NORMAL_POLL_MS,
    BATCH_SIZE, PRICE_RANGES, REMOVED_SYNC_MS, BOUNTY_POLL_MS, BOUNTY_MODE, API_BASE,
} from "./config.js";
import { formatUsd, calcChange, hexToRgba, flashCopied, doCopy, delay } from "./ui.js";
import { logAdded, logMilestones, logRemoved, scheduleSaveSession, exportCSV, exportWinnersLosers } from "./session.js";
import { getCoin, executeBuy, executeSell, executeSellAll, validateMetadata, postRemoved, getRemoved, prewarm, getBountyTokens, hasBounty } from "./api.js";
import { updateProfitMeter, saveTradeToServer, updateMetersGrid } from "./profit.js";
import { updateSidebar, updateStats } from "./sidebar.js";
import { record as recordOhlc } from "./ohlc.js";

// USD market cap = marketCapSol × SOL price. Refresh it from the backend once.
let SOL_PRICE = 150;
window.__SOL_PRICE__ = SOL_PRICE;
fetch(`${API_BASE}/api/state`)
    .then((r) => r.json())
    .then((s) => { if (s && s.solPrice) { SOL_PRICE = Number(s.solPrice) || SOL_PRICE; window.__SOL_PRICE__ = SOL_PRICE; } })
    .catch(() => {});

// ── DOM Refs (cached once) ────────────────────────────────────────────────────
const newTokensList    = document.getElementById("new-tokens-list");
const activeCountEl    = document.getElementById("active-tokens-count");
const blacklistCountEl = document.getElementById("blacklisted-count");
const inviewCountEl    = document.getElementById("inview-count");
const rangeBucketsEl   = document.getElementById("range-buckets");
const filterBtns       = document.querySelectorAll(".filter-btn");
// The Dev Share column becomes Current MCap only while the chart narrows the list.
let layoutOpen = false;               // set by the chart panel, never sniffed from CSS
const inSidebar = () => layoutOpen;

const modeBtns         = document.querySelectorAll(".mode-btn");
const clearFiltersBtn  = document.getElementById("clear-filters");
const sidebarModeLabel = document.getElementById("sidebar-mode-label");
const modeSwitch       = document.getElementById("mode-switch");
const modeBadgeEl      = document.getElementById("mode-badge");

// ── Bounty-only mode: pending tokens cache ─────────────────────────────────
let _pendingWSTokens = new Map(); // mint -> {data, timestamp}

// ═══════════════════════════════════════════════════════════════════════════════
//  FILTERS
// ═══════════════════════════════════════════════════════════════════════════════

export function initFilterButtons() {
    filterBtns.forEach(btn => {
        const idx   = parseInt(btn.dataset.range, 10);
        const range = PRICE_RANGES[idx];
        btn.addEventListener("click", () => {
            state.toggleFilter(idx);
            if (state.activeFilters.has(idx)) {
                btn.classList.add("active");
                btn.style.borderColor = range.color;
                btn.style.color       = range.color;
                btn.style.background  = hexToRgba(range.color, 0.13);
            } else {
                btn.classList.remove("active");
                btn.style.borderColor = "";
                btn.style.color       = "";
                btn.style.background  = "";
            }
            clearFiltersBtn.style.display = state.activeFilters.size > 0 ? "flex" : "none";
            sortTokens();
            applyFiltersToDOM();
            updateInViewCount();
            updateSidebar();
        });
    });

    modeBtns.forEach(btn => {
        btn.addEventListener("click", () => {
            modeBtns.forEach(b => b.classList.remove("active"));
            btn.classList.add("active");
            state.setFilterMode(btn.dataset.mode);
            if (sidebarModeLabel) sidebarModeLabel.textContent = state.filterMode === "ath" ? "by ATH" : "by Current Price";
            sortTokens();
            applyFiltersToDOM();
            updateInViewCount();
            updateSidebar();
        });
    });

    clearFiltersBtn.addEventListener("click", () => {
        state.clearFilters();
        filterBtns.forEach(btn => {
            btn.classList.remove("active");
            btn.style.borderColor = "";
            btn.style.color       = "";
            btn.style.background  = "";
        });
        clearFiltersBtn.style.display = "none";
        sortTokens();
        applyFiltersToDOM();
        updateInViewCount();
        updateSidebar();
    });
}

function getFilterValue(token) {
    return state.filterMode === "ath" ? token.ath : token.mc;
}

function getRangeIndex(value) {
    return PRICE_RANGES.findIndex(r => value >= r.min && value < r.max);
}

function getRangeClass(mc) {
    const idx = getRangeIndex(mc);
    return idx >= 0 ? PRICE_RANGES[idx].cls : "range-1";
}

function tokenMatchesFilter(token) {
    if (state.activeFilters.size === 0) return true;
    return state.activeFilters.has(getRangeIndex(getFilterValue(token)));
}

export function applyFiltersToDOM() {
    for (const [mint, token] of state.tokens) {
        const row = document.getElementById(`token-${mint}`);
        if (!row) continue;
        tokenMatchesFilter(token) ? row.classList.remove("row-hidden") : row.classList.add("row-hidden");
    }
}

export function updateInViewCount() {
    if (state.activeFilters.size === 0) { inviewCountEl.textContent = state.tokens.size; return; }
    let n = 0;
    for (const [, t] of state.tokens) { if (tokenMatchesFilter(t)) n++; }
    inviewCountEl.textContent = n;
}

// ═══════════════════════════════════════════════════════════════════════════════
//  MODE
// ═══════════════════════════════════════════════════════════════════════════════

const MODE_META = {
    monitor: { badge: "● MONITOR", badgeClass: "mode-monitor" },
    manual:  { badge: "✋ MANUAL", badgeClass: "mode-manual" },
    execute: { badge: "⚡ EXECUTE", badgeClass: "mode-execute" },
};

function applyMode(mode) {
    if (!MODE_META[mode]) mode = "monitor";
    state.setAppMode(mode);
    const meta = MODE_META[mode];

    if (modeBadgeEl) {
        modeBadgeEl.textContent = meta.badge;
        modeBadgeEl.className = "mode-badge " + meta.badgeClass;
    }
    if (modeSwitch) {
        modeSwitch.querySelectorAll("[data-mode]").forEach((btn) => {
            btn.classList.toggle("active", btn.dataset.mode === mode);
        });
    }
    import("./settings.js").then(m => m.updateSidebarStrategyLabel()).catch(() => {});
}

/** Ask the server to change mode; returns true when it accepted. */
async function requestMode(newMode) {
    if (newMode === state.appMode) return false;
    if (newMode === "manual" && !confirm(
        "✋ Switch to MANUAL MODE?\n\nNo automatic entries. You place every order yourself from the " +
        "chart ticket (+ ORDER), and the bot only reports prices."
    )) return false;
    if (newMode === "execute") {
        const lines = [];
        if (state.execTargetMc > 0) lines.push(`MC Target: sell at $${state.execTargetMc.toLocaleString()}`);
        if (state.execProfitPct > 0) lines.push(`Profit %: sell at +${state.execProfitPct}% gain`);
        if (lines.length === 0) lines.push("Trailing stop only");
        if (!confirm(
            `⚡ Switch to EXECUTE MODE?\n\nBuys: market cap ≥ $${state.execEntryMc.toLocaleString()}\n` +
            `Sells: ${lines.join(" or ")}\nStop loss: ${state.execStopLossPct}% trailing\n\n` +
            "Make sure your wallet has SOL."
        )) return false;
    }

    const { setMode } = await import("./api.js");
    try {
        const data = await setMode(newMode);
        if (data?.ok) { applyMode(data.mode); return true; }
        alert(`Could not switch to ${newMode.toUpperCase()} mode.\n\n` +
            (data?.error || "The bot refused the change.") +
            "\n\nIf this is a new mode, restart the bot once so the server accepts it.");
    } catch (err) {
        alert(`Mode switch failed: ${err && err.message ? err.message : err}`);
    }
    return false;
}

export function initModeButton() {
    if (!modeSwitch) return;
    modeSwitch.querySelectorAll("[data-mode]").forEach((btn) => {
        btn.addEventListener("click", (e) => {
            e.stopPropagation();
            requestMode(btn.dataset.mode);
        });
    });
}

export async function syncModeFromServer() {
    try {
        const { getMode } = await import("./api.js");
        const data = await getMode();
        if (data?.mode) applyMode(data.mode);
    } catch { /* retry on next cycle */ }
}

// ═══════════════════════════════════════════════════════════════════════════════
//  WEBSOCKET
// ═══════════════════════════════════════════════════════════════════════════════

let _ws = null;
const _seenEvents = new Map();          // dedupe key -> timestamp
const _pendingTradeSubs = new Set();
const _subscribedMints = new Set();     // what the server is currently sending
let _tradeSubTimer = null;

/**
 * Terminal-side filtering. The server sends everything; this decides what the
 * dashboard keeps: SOL-paired pump tokens, no blacklisted mints, no duplicate
 * fills, no malformed frames.
 */
function acceptWsEvent(data) {
    const mint = String(data.mint || "");
    if (mint.length < 32 || !mint.endsWith("pump")) return false;
    if (data.isSolQuote === false) return false;
    if (state.blacklisted.has(mint)) return false;

    const sig = data.signature || "";
    if (sig) {
        const key = `${sig}:${mint}:${data.txType || ""}`;
        if (_seenEvents.has(key)) return false;           // same fill twice
        const now = Date.now();
        _seenEvents.set(key, now);
        if (_seenEvents.size > 5000) {
            for (const [k, t] of _seenEvents) if (now - t > 60_000) _seenEvents.delete(k);
        }
    }
    return true;
}

/** A trade on a token we track: price, ATH, and the 1m candle it belongs to. */
function applyTrade(data) {
    const token = state.tokens.get(data.mint);
    if (!token) return;                                    // not in our list
    const mcSol = Number(data.marketCapSol);
    if (!isFinite(mcSol) || mcSol <= 0) return;

    const mc = mcSol * (SOL_PRICE || 0);
    if (!mc) return;
    if (data.tokenTotalSupply) token.supply = Number(data.tokenTotalSupply);
    token.mc = mc;
    if (mc > token.ath) token.ath = mc;
    token.lastWsUpdate = Date.now();
    recordOhlc(data.mint, mc);
    updateTokenUI(data.mint, null, null);
}

/** Subscribe to trades for new tokens in small batches instead of one by one. */
function queueTradeSub(mint) {
    if (!mint) return;
    _pendingTradeSubs.add(mint);
    if (!_tradeSubTimer) _tradeSubTimer = setTimeout(() => flushTradeSubs(false), 500);
}

function flushTradeSubs(all) {
    if (all) for (const mint of state.tokens.keys()) _pendingTradeSubs.add(mint);
    if (!_ws || _ws.readyState !== 1 || !_pendingTradeSubs.size) return;
    const keys = [..._pendingTradeSubs].slice(0, 500);
    keys.forEach((k) => { _pendingTradeSubs.delete(k); _subscribedMints.add(k); });
    _ws.send(JSON.stringify({ method: "subscribeTokenTrade", keys }));
    _tradeSubTimer = _pendingTradeSubs.size ? setTimeout(() => flushTradeSubs(false), 500) : null;
}

/** A token left the board: stop the server streaming its trades to us. */
function dropTradeSub(mint) {
    _pendingTradeSubs.delete(mint);
    if (!_subscribedMints.delete(mint)) return;
    if (_ws && _ws.readyState === 1) {
        _ws.send(JSON.stringify({ method: "unsubscribeTokenTrade", keys: [mint] }));
    }
}

export function initWebSocket() {
    const ws = new WebSocket(WS_URI);
    _ws = ws;
    ws.onopen = () => {
        console.log("[WS] Connected");
        _subscribedMints.clear();   // a new socket starts with no subscriptions
        ws.send(JSON.stringify({ method: "subscribeNewToken" }));
        if (state.tokens.size) flushTradeSubs(true);
    };
    ws.onmessage = async (event) => {
        const data = JSON.parse(event.data);
        if (!data.mint) return;

        // ── Creation statistics: update the row in place ────────────────────
        if (data.txType === "create_stats") { applyCreateStats(data); return; }

        // ── Trades: the terminal decides what matters ───────────────────────
        if (data.txType === "buy" || data.txType === "sell") {
            if (!acceptWsEvent(data)) return;
            applyTrade(data);
            return;
        }

        if (!acceptWsEvent(data)) return;

        const isCreate = data.txType
            ? data.txType === "create"
            : Boolean(data.bondingCurveKey);

        // ── New token ───────────────────────────────────────────────────────
        if (isCreate) {
            if (state.tokens.has(data.mint)) return;   // already on the board
            if (BOUNTY_MODE) {
                // Bounty-only mode: cache silently until a bounty is seen.
                _pendingWSTokens.set(data.mint, { data, timestamp: Date.now() });
                if (_pendingWSTokens.size > 500) {
                    const cutoff = Date.now() - 60000;
                    for (const [m, e] of _pendingWSTokens) {
                        if (e.timestamp < cutoff) _pendingWSTokens.delete(m);
                    }
                }
                return;
            }

            const mc = (data.marketCapSol || 0) * SOL_PRICE;
            recordOhlc(data.mint, mc);
            const now = Date.now();
            const token = {
                symbol:              data.symbol || "?",
                name:                data.name || "",
                mint:                data.mint,
                uri:                 data.uri || "",
                creator:             data.traderPublicKey || "",
                supply:              Number(data.tokenTotalSupply) || null,
                mc:                  mc,
                ath:                 mc,
                type:                "new",
                createdAt:           now,
                lastPriceChangeTime: now,
                previousMc:          mc,
                hasCrossed5k:        false,
                milestones:          { crossed25k: null, crossed35k: null },
                executedBuy:         false,
                executedSell:        false,
                devPct:              null,
                devUsd:              null,
                bundlerPct:          null,
                traderPublicKey:     data.traderPublicKey || "",
                solAmount:           data.solAmount || "",
            };
            state.tokens.set(data.mint, token);
            queueTradeSub(data.mint);
            logAdded(data.mint, token);
            renderToken(data.mint);
            updateStats();
            updateInViewCount();
            updateSidebar();
            scheduleSaveSession();
            return;
        }

        // Migrations are no longer tracked: the tab was removed.
    };
    ws.onclose = () => { console.log("[WS] Closed — reconnecting in 2s"); setTimeout(initWebSocket, 2000); };
    ws.onerror = () => ws.close();
}

// ═══════════════════════════════════════════════════════════════════════════════
//  BOUNTY TOKEN POLLING — primary token source for bounty-only mode
// ═══════════════════════════════════════════════════════════════════════════════

/**
 * Fetch bounty-linked tokens from backend and inject any new ones into the DOM.
 * This is the PRIMARY mechanism for tokens appearing on the dashboard.
 */
export async function pollBountyTokens() {
    try {
        const data = await getBountyTokens();
        if (!data || !data.mints || !Array.isArray(data.mints)) return;

        let added = 0;
        for (const mint of data.mints) {
            if (state.blacklisted.has(mint) || state.tokens.has(mint)) continue;

            // Check pending WS cache first (fast, no HTTP call)
            let symbol = "?";
            let initialMc = 0;
            const pending = _pendingWSTokens.get(mint);
            if (pending) {
                const pd = pending.data;
                symbol = pd.symbol || "?";
                initialMc = pd.marketCapSol ? pd.marketCapSol * 150 : 0;
                _pendingWSTokens.delete(mint);
            } else {
                // Fetch from pump.fun API
                try {
                    const coinData = await getCoin(mint);
                    symbol = coinData.symbol || "?";
                    initialMc = coinData.usd_market_cap || coinData.market_cap
            || ((coinData.marketCapSol || 0) * SOL_PRICE);
                } catch {
                    // Use bounty metadata if available
                    const bountyInfo = data.tokens?.[mint];
                    symbol = bountyInfo?.token_symbol || "?";
                    initialMc = 0;
                }
            }

            const now = Date.now();
            const token = {
                symbol,
                mc:                  initialMc,
                ath:                 initialMc,
                type:                "new",
                createdAt:           now,
                lastPriceChangeTime: now,
                previousMc:          initialMc,
                hasCrossed5k:        false,
                milestones:          { crossed25k: null, crossed35k: null },
                executedBuy:         false,
                executedSell:        false,
                devPct:              null,
                devUsd:              null,
                bundlerPct:          null,
                traderPublicKey:     "",
                solAmount:           "",
            };
            state.tokens.set(mint, token);
            logAdded(mint, token);
            renderToken(mint);
            added++;
        }

        if (added > 0) {
            updateStats();
            updateInViewCount();
            updateSidebar();
            scheduleSaveSession();
            console.log(`[BOUNTY] Injected ${added} new bounty-linked token(s)`);
        }
    } catch (e) {
        // Silent — will retry on next poll
    }
}

/**
 * Start periodic polling for bounty-linked tokens from the backend.
 */
export function startBountyTokenPolling() {
    // Immediate first poll
    setTimeout(() => pollBountyTokens(), 500);
    // Then periodic
    setInterval(() => pollBountyTokens(), BOUNTY_POLL_MS);
}

// ═══════════════════════════════════════════════════════════════════════════════
//  TOKEN RENDERING
// ═══════════════════════════════════════════════════════════════════════════════

function formatTimerText(token) {
    if (token.belowLimitSince) {
        const elapsed = Math.floor((Date.now() - token.belowLimitSince) / 1000);
        const remaining = Math.max(0, state.pruneDropTimeout - elapsed);
        return `<span class="timer-danger">Pruning in ${remaining}s</span>`;
    }
    if (token.mc >= 5000) return `<span class="timer-safe">Safe</span>`;
    const below5kSince = token.below5kSince || token.createdAt;
    const elapsed = Math.floor((Date.now() - below5kSince) / 1000);
    const remaining = Math.max(0, state.prune5kTimeout - elapsed);
    if (remaining > 0) return `<span class="timer-warning">${remaining}s left</span>`;
    return `<span class="timer-danger">Overdue (${elapsed}s)</span>`;
}

function renderActionButton(mint, token) {
    // Buy is always live; Sell is visible but disabled until the token is held.
    const held = Boolean(token.buyConfirmed && !token.executedSell);
    const beLabel = token.isBreakevenStop ? "BE ✓" : "BE";
    const beClass = token.isBreakevenStop ? "manual-be-btn be-active" : "manual-be-btn";
    return `<div class="action-buttons-wrapper">
        <button class="row-buy-btn" onclick="window.handleRowBuy('${mint}')" title="Open the chart and buy">Buy</button>
        <button class="row-sell-btn" onclick="window.handleManualSell('${mint}')" ${held ? "" : "disabled"} title="${held ? "Sell the position" : "Nothing bought yet"}">Sell</button>
        <button class="${beClass}" onclick="window.handleMoveToBreakeven('${mint}')" ${held ? "" : "disabled"} title="Move the stop to break-even">${beLabel}</button>
    </div>`;
}

// ── Dev Share / Bundlers ─────────────────────────────────────────────────────
// Dev Share is every buy in the creation block, priced in USD at the live rate.
// Bundlers are clusters of buys arriving under 7ms apart after that block that
// together took more than 15% of supply; the server decides, this only formats.
function formatDevShare(token) {
    if (token.devPct === null || token.devPct === undefined) return "—";
    const pct = `${token.devPct.toFixed(2)}%`;
    const usd = token.devUsd ? `<span class="share-usd">${formatUsd(token.devUsd)}</span>` : "";
    return `<span class="share-pct">${pct}</span>${usd}`;
}

function formatBundler(token) {
    if (token.bundlerPct === null || token.bundlerPct === undefined) return "—";
    if (!(token.bundlerPct > 0)) return `<span class="share-none">0%</span>`;
    return `<span class="share-pct share-bundler">${token.bundlerPct.toFixed(2)}%</span>`;
}

function applyCreateStats(data) {
    const token = state.tokens.get(data.mint);
    if (!token) return;
    if (data.devPct !== null && data.devPct !== undefined) token.devPct = data.devPct;
    if (data.devSol !== null && data.devSol !== undefined && SOL_PRICE) {
        token.devUsd = data.devSol * SOL_PRICE;
    }
    if (data.bundlerPct !== null && data.bundlerPct !== undefined) {
        token.bundlerPct = data.bundlerPct;
    }
    const row = document.getElementById(`token-${data.mint}`);
    if (!row) return;
    const devEl = row.querySelector(".devshare");
    if (devEl) {
            const d = devEl.querySelector(".cell-dev");
            const m = devEl.querySelector(".cell-mcap");
            if (d) d.innerHTML = formatDevShare(token);
            if (m) m.textContent = formatUsd(token.mc);
        }
    const bunEl = row.querySelector(".bundlers");
    if (bunEl) bunEl.innerHTML = formatBundler(token);
}

export function renderToken(mint) {
    const token = state.tokens.get(mint);
    if (!token) return;

    // Re-rendering an existing token must update its row, never add a second one.
    if (document.getElementById(`token-${mint}`)) {
        updateTokenUI(mint, null, null);
        return;
    }

    const isHot = token.mc >= HOT_THRESHOLD;
    const row = document.createElement("div");
    row.className = `token-row ${getRangeClass(token.mc)}${tokenMatchesFilter(token) ? "" : " row-hidden"}`;
    row.id = `token-${mint}`;
    row.dataset.mint = mint;
    row.innerHTML = `
        <div class="col symbol" title="Open chart">
            <span class="symbol-text">${token.symbol}</span>${isHot ? '<span class="hot-badge">🔥 LIVE</span>' : ''}<span class="copy-btn" data-copy-mint="${mint}" title="Copy contract address">⧉</span>
        </div>
        <div class="col devshare">${formatDevShare(token)}</div>
        <div class="col bundlers">${formatBundler(token)}</div>
        <div class="col timer">${formatTimerText(token)}</div>
        <div class="col mc">${formatUsd(token.mc)}</div>
        <div class="col ath">${formatUsd(token.ath)}</div>
        <div class="col change neutral">—</div>
        <div class="col mint">${mint}</div>
        <div class="col col-action">${renderActionButton(mint, token)}</div>
    `;
    const list = newTokensList;
    if (list) {
        // The entrance animation belongs to the row's first appearance only.
        row.classList.add("row-enter");
        row.addEventListener("animationend", () => row.classList.remove("row-enter"), { once: true });
        list.prepend(row);
    }
}

export function updateTokenUI(mint, flashType, change) {
    const token = state.tokens.get(mint);
    const row   = document.getElementById(`token-${mint}`);
    if (!token || !row) return;

    row.querySelector(".mc").textContent  = formatUsd(token.mc);
    const shareCell = row.querySelector(".devshare");
    if (shareCell) shareCell.innerHTML = formatDevShare(token);
    row.querySelector(".ath").textContent = formatUsd(token.ath);

    const devCell = row.querySelector(".devshare");
    if (devCell) devCell.innerHTML = formatDevShare(token);
    const bunCell = row.querySelector(".bundlers");
    if (bunCell) bunCell.innerHTML = formatBundler(token);

    const changeEl = row.querySelector(".change");
    if (change) { changeEl.textContent = change.text; changeEl.className = `col change ${change.dir}`; }
    else        { changeEl.textContent = "—"; changeEl.className = "col change neutral"; }

    const timerEl = row.querySelector(".timer");
    if (timerEl) timerEl.innerHTML = formatTimerText(token);

    const actionEl = row.querySelector(".col-action");
    if (actionEl) actionEl.innerHTML = renderActionButton(mint, token);

    const matches = tokenMatchesFilter(token);
    const nextClass = `token-row ${getRangeClass(token.mc)}${matches ? "" : " row-hidden"}`;
    if (row.className !== nextClass) row.className = nextClass;

    const symEl = row.querySelector(".symbol");
    if (symEl) {
        const isHot = token.mc >= HOT_THRESHOLD;
        let hotBadge = symEl.querySelector(".hot-badge");
        if (isHot && !hotBadge) {
            hotBadge = document.createElement("span");
            hotBadge.className = "hot-badge";
            hotBadge.textContent = "🔥 LIVE";
            symEl.appendChild(hotBadge);
        } else if (!isHot && hotBadge) hotBadge.remove();
    }

    // No per-tick flashing: prices update in place, and a 0.9s animation
    // restarted on every 600ms poll made every row strobe continuously.
}

export function updateRowExecStatus(mint, status, mc) {
    const row = document.getElementById(`token-${mint}`);
    if (!row) return;
    let badge = row.querySelector(".exec-badge");
    if (!badge) {
        badge = document.createElement("span");
        badge.className = "exec-badge";
        const symCol = row.querySelector(".symbol");
        if (symCol) symCol.appendChild(badge);
    }
    const mcText = mc ? ` @ ${formatUsd(mc)}` : "";
    if (status === "bought")         { badge.textContent = ` [BUY ✓${mcText}]`; badge.className = "exec-badge exec-bought"; }
    else if (status === "sold")      { badge.textContent = ` [SELL ✓${mcText}]`; badge.className = "exec-badge exec-sold"; }
    else if (status === "stop_loss") { badge.textContent = ` [STOP ✓${mcText}]`; badge.className = "exec-badge exec-stop"; }
}

// Remove a token from the board (and stop its trade stream).
window.removeToken = function(mint, reason) { removeToken(mint, reason || 'manual'); };

window.handleMoveToBreakeven = function(mint) {    const token = state.tokens.get(mint);
    if (!token || token.isBreakevenStop) return;
    token.isBreakevenStop = true;
    token.stopMc = token.entryMc || token.mc;
    console.log(`[EXEC] BE activated for ${token.symbol} — stop floor set to ${formatUsd(token.stopMc)}`);
    const row = document.getElementById(`token-${mint}`);
    if (row) {
        const actionCol = row.querySelector(".col-action");
        if (actionCol) actionCol.innerHTML = renderActionButton(mint, token);
        const badge = row.querySelector(".exec-badge");
        if (badge && !badge.textContent.includes("[BE]")) badge.textContent += " [BE]";
    }
};

window.handleManualSell = async function(mint) {
    const token = state.tokens.get(mint);
    if (!token) return;
    if (!confirm(`Sell all positions for ${token.symbol}?`)) return;
    const row = document.getElementById(`token-${mint}`);
    if (row) { const btn = row.querySelector(".manual-sell-btn"); if (btn) { btn.disabled = true; btn.textContent = "Selling..."; } }
    console.log(`[MANUAL] Sell requested for ${token.symbol}`);
    try {
        const data = await executeSell(mint, token.mc);
        if (data.signature) {
            console.log(`[MANUAL] Sell confirmed! Sig: ${data.signature.slice(0, 20)}...`);
            token.executedSell = true;
            updateRowExecStatus(mint, "sold", token.entryMc);
        } else {
            console.warn(`[MANUAL] Sell failed: ${data.error || "Unknown"}`);
            if (row) { const b = row.querySelector(".manual-sell-btn"); if (b) { b.disabled = false; b.textContent = "Sell"; } }
        }
    } catch (e) {
        console.error(`[MANUAL] Sell error:`, e);
        if (row) { const b = row.querySelector(".manual-sell-btn"); if (b) { b.disabled = false; b.textContent = "Sell"; } }
    }
};

// ═══════════════════════════════════════════════════════════════════════════════
//  PRUNING & REMOVAL
// ═══════════════════════════════════════════════════════════════════════════════

function checkPruning(token, mint) {
    if (state.blacklisted.has(mint)) return true;
    const now = Date.now();
    if (token.mc > 0 && token.mc < state.pruneDropThreshold) {
        if (!token.belowLimitSince) token.belowLimitSince = now;
        else if (now - token.belowLimitSince >= state.pruneDropTimeout * 1000) {
            removeToken(mint, `MC below $${state.pruneDropThreshold.toLocaleString()} for ${state.pruneDropTimeout}s`);
            return true;
        }
    } else token.belowLimitSince = null;

    if (token.mc > 0 && token.mc < 5000) {
        if (!token.below5kSince) token.below5kSince = now;
        else if (now - token.below5kSince >= state.prune5kTimeout * 1000) {
            removeToken(mint, `MC below $5k for ${state.prune5kTimeout}s`);
            return true;
        }
    } else if (token.mc >= 5000) { token.below5kSince = null; token.hasCrossed5k = true; }
    return false;
}

export function removeToken(mint, reason) {
    const token = state.tokens.get(mint);
    if (token) {
        logRemoved(mint, token, reason);
        if (token.milestones?.crossed25k && !token.milestones?.crossed35k) {
            const SLOTS = ["12am–3am","3am–6am","6am–9am","9am–12pm","12pm–3pm","3pm–6pm","6pm–9pm","9pm–12am"];
            const slotLabel = SLOTS[Math.floor((token.milestones.crossed25k + 18_000_000) / 3_600_000) % 8] || "?";
            saveTradeToServer({
                symbol: token.symbol, mint, result: "loser", sellReason: reason || "manual",
                hit25kAt: new Date(token.milestones.crossed25k).toISOString(),
                hit35kAt: "", timeSlot: slotLabel,
                traderPublicKey: token.traderPublicKey, solAmount: token.solAmount,
                entryMc: token.entryMc ? "$" + Number(token.entryMc).toLocaleString() : "",
                exitMc: token.mc ? "$" + Number(token.mc).toLocaleString() : "",
            });
        }
    }
    state.tokens.delete(mint);
    state.blacklisted.add(mint);
    dropTradeSub(mint);
    const row = document.getElementById(`token-${mint}`);
    if (row) {
        row.style.transition = "opacity 0.3s ease, transform 0.3s ease";
        row.style.opacity = "0";
        row.style.transform = "translateX(18px)";
        setTimeout(() => row.remove(), 320);
    }
    if (token) {
        postRemoved({ symbol: token.symbol, mint, final_mc: token.mc || 0, peak_ath: token.ath || 0, reason: reason || "manual", removed_at: new Date().toISOString() }).catch(() => {});
        state.removedTokensList.unshift({ symbol: token.symbol, mint, final_mc: token.mc || 0, peak_ath: token.ath || 0, reason: reason || "manual", removed_at: new Date().toISOString() });
    }
    renderRemovedTokens();
    updateStats();
    updateInViewCount();
    updateSidebar();
    scheduleSaveSession();
}

// ═══════════════════════════════════════════════════════════════════════════════
//  WS PRICE BROADCAST (real-time from backend, replaces HTTP polling)
// ═══════════════════════════════════════════════════════════════════════════════

let _broadcastWs = null;

/**
 * Connect to the backend PriceBroadcaster WS.
 * Every price_update message sets lastWsUpdate on the token so the next
 * poll cycle skips the HTTP call and uses the WS-provided price.
 */
export function initPriceBroadcast() {
    function connect() {
        if (_broadcastWs && _broadcastWs.readyState <= 1) return;
        try {
            _broadcastWs = new WebSocket(BROADCAST_WS_URI);
            _broadcastWs.onopen = () => {
                console.log("[WS-BROADCAST] Connected to backend price stream");
            };
            _broadcastWs.onmessage = (event) => {
                try {
                    const msg = JSON.parse(event.data);
                    if (msg.type !== "price_update") return;
                    const { mint, usd_market_cap: mc } = msg;
                    if (!mint || mc == null) return;
                    if (state.blacklisted.has(mint)) return;
                    const token = state.tokens.get(mint);
                    if (!token) return;

                    // Stamp the token with the WS update time
                    token.lastWsUpdate = Date.now();
                    token.mc = mc;
                    recordOhlc(mint, mc);
                    if (mc > token.ath) token.ath = mc;
                    token.lastPriceChangeTime = Date.now();

                    // Immediately apply changes and business logic
                    if (checkPruning(token, mint)) return;

                    // Milestones & trailing stop (same as fetchAndUpdateToken)
                    if (!token.milestones) token.milestones = { crossed25k: null, crossed35k: null };

                    if (token.executedBuy && !token.executedSell && token.buyConfirmed) {
                        const slMult = 1 - state.execStopLossPct / 100;
                        const beFloor = token.isBreakevenStop ? (token.entryMc || 0) : 0;
                        if (!token.peakMcAfterBuy) token.peakMcAfterBuy = token.entryMc || mc;
                        if (!token.stopMc) token.stopMc = Math.max(token.peakMcAfterBuy * slMult, beFloor);
                        if (mc > token.peakMcAfterBuy) {
                            token.peakMcAfterBuy = mc;
                            token.stopMc = Math.max(mc * slMult, beFloor);
                        }
                    }

                    if (mc >= state.execEntryMc && !token.milestones.crossed25k) {
                        token.milestones.crossed25k = Date.now();
                        logMilestones(mint, token);
                    }
                    if (token.milestones.crossed25k && !token.milestones.crossed35k && mc >= state.execEntryMc) {
                        if (state.execTargetMc > 0 && mc >= state.execTargetMc) {
                            token.milestones.crossed35k = Date.now();
                            logMilestones(mint, token);
                            updateProfitMeter();
                            updateMetersGrid();
                            const SLOTS = ["12am–3am","3am–6am","6am–9am","9am–12pm","12pm–3pm","3pm–6pm","6pm–9pm","9pm–12am"];
                            saveTradeToServer({
                                symbol: token.symbol, mint, result: "winner", sellReason: "TARGET_PROFIT",
                                hit25kAt: new Date(token.milestones.crossed25k).toISOString(),
                                hit35kAt: new Date().toISOString(),
                                timeSlot: SLOTS[Math.floor((token.milestones.crossed25k + 18_000_000) / 3_600_000) % 8] || "?",
                                traderPublicKey: token.traderPublicKey, solAmount: token.solAmount,
                                entryMc: token.entryMc ? "$" + Number(token.entryMc).toLocaleString() : "",
                                exitMc: mc ? "$" + Number(mc).toLocaleString() : "",
                            });
                        }
                    }

                    // Flash direction
                    const prevMc = token.previousMc || mc;
                    const flashType = mc > prevMc ? "up" : mc < prevMc ? "down" : null;
                    token.previousMc = mc;

                    // Prewarm
                    if (mc >= 20000 && mc < 25000 && state.appMode === "execute") {
                        prewarm().catch(() => {});
                    }

                    updateTokenUI(mint, flashType, null);
                } catch (e) {
                    // Silently ignore malformed messages
                }
            };
            _broadcastWs.onclose = () => {
                console.log("[WS-BROADCAST] Disconnected — will reconnect in 3s");
                _broadcastWs = null;
                setTimeout(connect, 3000);
            };
            _broadcastWs.onerror = () => {
                _broadcastWs.close();
            };
        } catch (e) {
            console.warn("[WS-BROADCAST] Failed to connect:", e);
            setTimeout(connect, 5000);
        }
    }
    connect();
}

// ═══════════════════════════════════════════════════════════════════════════════
//  POLLING LOOPS
// ═══════════════════════════════════════════════════════════════════════════════

async function fetchAndUpdateToken(mint) {
    if (state.blacklisted.has(mint)) return;
    const token = state.tokens.get(mint);
    if (!token) return;
    if (checkPruning(token, mint)) return;

    // ── WS bypass: if backend broadcaster pushed a price in the last 500ms,
    //    skip the HTTP round-trip and use the cached WS value directly.
    const wsAge = Date.now() - (token.lastWsUpdate || 0);
    if (token.lastWsUpdate && wsAge < 500) {
        await _processTokenPrice(mint, true);
        return;
    }

    try {
        const data = await getCoin(mint);
        const rawMc  = data.usd_market_cap ?? data.market_cap ?? 0;
        const rawAth = data.ath_usd_market_cap ?? data.ath_market_cap ?? 0;

        const tokenRef = state.tokens.get(mint);
        if (!tokenRef) return;
        tokenRef.mc = rawMc;
        recordOhlc(mint, rawMc);
        if (rawAth > 0) tokenRef.ath = Math.max(tokenRef.ath, rawAth, rawMc);
        else            tokenRef.ath = Math.max(tokenRef.ath, rawMc);
        if (checkPruning(tokenRef, mint)) return;

        // Prewarm
        if (rawMc >= 20000 && rawMc < 25000 && state.appMode === "execute") prewarm().catch(() => {});

        let flashType = null;
        let change    = null;
        if (rawMc > 0) {
            if (rawMc > tokenRef.previousMc) flashType = "up";
            else if (rawMc < tokenRef.previousMc) flashType = "down";
            change = calcChange(rawMc, tokenRef.previousMc);
            if (rawMc !== tokenRef.previousMc) { tokenRef.lastPriceChangeTime = Date.now(); tokenRef.previousMc = rawMc; }
            tokenRef.mc = rawMc;
            recordOhlc(mint, rawMc);
            if (rawAth > 0) tokenRef.ath = Math.max(tokenRef.ath, rawAth, rawMc);
            else            tokenRef.ath = Math.max(tokenRef.ath, rawMc);
        }

        if (rawMc > 0) {
            if (!tokenRef.milestones) tokenRef.milestones = { crossed25k: null, crossed35k: null };

            // Trailing stop
            if (tokenRef.executedBuy && !tokenRef.executedSell && tokenRef.buyConfirmed) {
                const slMult = 1 - state.execStopLossPct / 100;
                const beFloor = tokenRef.isBreakevenStop ? (tokenRef.entryMc || 0) : 0;
                if (!tokenRef.peakMcAfterBuy) tokenRef.peakMcAfterBuy = tokenRef.entryMc || tokenRef.mc;
                if (!tokenRef.stopMc) tokenRef.stopMc = Math.max(tokenRef.peakMcAfterBuy * slMult, beFloor);
                if (rawMc > tokenRef.peakMcAfterBuy) { tokenRef.peakMcAfterBuy = rawMc; tokenRef.stopMc = Math.max(rawMc * slMult, beFloor); }
            }

            // Milestones
            if (!tokenRef.milestones.crossed25k && tokenRef.mc >= state.execEntryMc) {
                tokenRef.milestones.crossed25k = Date.now();
                logMilestones(mint, tokenRef);
            }
            if (tokenRef.milestones.crossed25k && !tokenRef.milestones.crossed35k && tokenRef.mc >= state.execEntryMc) {
                if (state.execTargetMc > 0 && tokenRef.mc >= state.execTargetMc) {
                    tokenRef.milestones.crossed35k = Date.now();
                    logMilestones(mint, tokenRef);
                    updateProfitMeter();
                    updateMetersGrid();
                    const SLOTS = ["12am–3am","3am–6am","6am–9am","9am–12pm","12pm–3pm","3pm–6pm","6pm–9pm","9pm–12am"];
                    saveTradeToServer({ symbol: tokenRef.symbol, mint, result: "winner", sellReason: "TARGET_PROFIT",
                        hit25kAt: new Date(tokenRef.milestones.crossed25k).toISOString(),
                        hit35kAt: new Date().toISOString(),
                        timeSlot: SLOTS[Math.floor((tokenRef.milestones.crossed25k + 18_000_000) / 3_600_000) % 8] || "?",
                        traderPublicKey: tokenRef.traderPublicKey, solAmount: tokenRef.solAmount,
                        entryMc: tokenRef.entryMc ? "$" + Number(tokenRef.entryMc).toLocaleString() : "",
                        exitMc: tokenRef.mc ? "$" + Number(tokenRef.mc).toLocaleString() : "",
                    });
                }
            }
        }
        if (rawMc > 0) updateTokenUI(mint, flashType, change);
    } catch { /* silent */ }
}

/**
 * Process token price from WS cache — same business logic as fetchAndUpdateToken
 * but without the HTTP call. Called when a WS broadcast arrived within 500ms.
 */
async function _processTokenPrice(mint, skipHttp) {
    const token = state.tokens.get(mint);
    if (!token || !skipHttp) return;
    if (checkPruning(token, mint)) return;

    const mc = token.mc;
    const prevMc = token.previousMc || mc;

    let flashType = null;
    if (mc > 0) {
        if (mc > prevMc) flashType = "up";
        else if (mc < prevMc) flashType = "down";
        token.lastPriceChangeTime = Date.now();
        token.previousMc = mc;

        if (!token.milestones) token.milestones = { crossed25k: null, crossed35k: null };

        // Trailing stop
        if (token.executedBuy && !token.executedSell && token.buyConfirmed) {
            const slMult = 1 - state.execStopLossPct / 100;
            const beFloor = token.isBreakevenStop ? (token.entryMc || 0) : 0;
            if (!token.peakMcAfterBuy) token.peakMcAfterBuy = token.entryMc || mc;
            if (!token.stopMc) token.stopMc = Math.max(token.peakMcAfterBuy * slMult, beFloor);
            if (mc > token.peakMcAfterBuy) {
                token.peakMcAfterBuy = mc;
                token.stopMc = Math.max(mc * slMult, beFloor);
            }
        }

        // Milestones
        if (!token.milestones.crossed25k && mc >= state.execEntryMc) {
            token.milestones.crossed25k = Date.now();
            logMilestones(mint, token);
        }
        if (token.milestones.crossed25k && !token.milestones.crossed35k && mc >= state.execEntryMc) {
            if (state.execTargetMc > 0 && mc >= state.execTargetMc) {
                token.milestones.crossed35k = Date.now();
                logMilestones(mint, token);
                updateProfitMeter();
                updateMetersGrid();
                const SLOTS = ["12am–3am","3am–6am","6am–9am","9am–12pm","12pm–3pm","3pm–6pm","6pm–9pm","9pm–12am"];
                saveTradeToServer({ symbol: token.symbol, mint, result: "winner", sellReason: "TARGET_PROFIT",
                    hit25kAt: new Date(token.milestones.crossed25k).toISOString(),
                    hit35kAt: new Date().toISOString(),
                    timeSlot: SLOTS[Math.floor((token.milestones.crossed25k + 18_000_000) / 3_600_000) % 8] || "?",
                    traderPublicKey: token.traderPublicKey, solAmount: token.solAmount,
                    entryMc: token.entryMc ? "$" + Number(token.entryMc).toLocaleString() : "",
                    exitMc: mc ? "$" + Number(mc).toLocaleString() : "",
                });
            }
        }

        // Prewarm
        if (mc >= 20000 && mc < 25000 && state.appMode === "execute") {
            prewarm().catch(() => {});
        }

        updateTokenUI(mint, flashType || null, null);
    }
}

async function fetchBatch(mints) {
    for (let i = 0; i < mints.length; i += BATCH_SIZE) {
        const chunk = mints.slice(i, i + BATCH_SIZE);
        await Promise.all(chunk.map(m => fetchAndUpdateToken(m)));
        if (i + BATCH_SIZE < mints.length) await delay(150);
    }
}

export async function pollHotTokens() {
    const hotMints = Array.from(state.tokens.keys()).filter(m => {
        if (state.blacklisted.has(m)) return false;
        const t = state.tokens.get(m);
        return t && t.mc >= HOT_THRESHOLD;
    });
    if (hotMints.length > 0) {
        for (const m of hotMints) { await fetchAndUpdateToken(m); await delay(120); }
        sortTokens(); updateSidebar(); updateInViewCount(); scheduleSaveSession();
    }
    setTimeout(pollHotTokens, HOT_POLL_MS);
}

export async function pollNormalTokens() {
    const normalMints = Array.from(state.tokens.keys()).filter(m => {
        if (state.blacklisted.has(m)) return false;
        const t = state.tokens.get(m);
        return t && t.mc < HOT_THRESHOLD;
    });
    if (normalMints.length > 0) await fetchBatch(normalMints);
    sortTokens(); updateSidebar(); updateInViewCount();
    updateProfitMeter(); updateMetersGrid(); scheduleSaveSession();
    setTimeout(pollNormalTokens, NORMAL_POLL_MS);
}

// ═══════════════════════════════════════════════════════════════════════════════
//  SORTING
// ═══════════════════════════════════════════════════════════════════════════════

let _lastSortAt = 0;

function sortTokens(force = false) {
    // Prices update every 600ms; re-ordering that often just makes rows jitter.
    const now = Date.now();
    if (!force && now - _lastSortAt < 2000) return;
    _lastSortAt = now;

    [newTokensList].forEach(listEl => {
        if (!listEl) return;
        const rows = Array.from(listEl.children);
        if (rows.length < 2) return;
        rows.sort((a, b) => {
            const mcA = state.tokens.get(a.id.replace("token-", ""))?.mc ?? 0;
            const mcB = state.tokens.get(b.id.replace("token-", ""))?.mc ?? 0;
            return mcB - mcA;
        });
        // Re-appending a node restarts its CSS animation, so only touch the DOM
        // when the order actually changed.
        const current = Array.from(listEl.children);
        if (rows.every((row, i) => row === current[i])) return;
        const frag = document.createDocumentFragment();
        rows.forEach(row => frag.appendChild(row));
        listEl.appendChild(frag);
    });
}

// ═══════════════════════════════════════════════════════════════════════════════
//  REMOVED TOKENS
// ═══════════════════════════════════════════════════════════════════════════════

function renderRemovedTokens() {
    const list = document.getElementById("removed-tokens-list");
    if (!list) return;
    if (state.removedTokensList.length === 0) {
        list.innerHTML = `<div class="token-row"><div class="col" style="grid-column:1/-1;text-align:center;color:#64748b;padding:2rem;">No removed tokens yet.</div></div>`;
        return;
    }
    list.innerHTML = state.removedTokensList.map(t => {
        const mc = t.final_mc ? formatUsd(parseFloat(t.final_mc)) : "—";
        const ath = t.peak_ath ? formatUsd(parseFloat(t.peak_ath)) : "—";
        const ts = t.timestamp ? new Date(t.timestamp).toLocaleString() : (t.removed_at || "—");
        const shortMint = (t.mint || "").slice(0, 8) + "…" + (t.mint || "").slice(-6);
        return `<div class="token-row range-1">
            <div class="col">${t.symbol || "?"}</div><div class="col mc">${mc}</div>
            <div class="col ath">${ath}</div><div class="col">${t.reason || "—"}</div>
            <div class="col">${ts}</div>
            <div class="col mint copyable" data-copy-mint="${t.mint || ""}">${shortMint}</div>
        </div>`;
    }).join("");
}

async function syncRemovedTokens() {
    try { const data = await getRemoved(); state.removedTokensList = Array.isArray(data) ? data : []; renderRemovedTokens(); }
    catch { /* silent */ }
}

export function startRemovedTokensSync() { syncRemovedTokens(); setInterval(syncRemovedTokens, REMOVED_SYNC_MS); }

// ═══════════════════════════════════════════════════════════════════════════════
//  VISUAL TIMERS
// ═══════════════════════════════════════════════════════════════════════════════

export function startVisualTimers() {
    setInterval(() => {
        for (const [mint, token] of state.tokens) {
            const row = document.getElementById(`token-${mint}`);
            if (!row) continue;
            const timerEl = row.querySelector(".timer");
            if (timerEl) timerEl.innerHTML = formatTimerText(token);
            checkPruning(token, mint);
        }
    }, 1000);
}

// ═══════════════════════════════════════════════════════════════════════════════
//  PANIC SELL ALL
// ═══════════════════════════════════════════════════════════════════════════════

export function initPanicSellAll() {
    const btn = document.getElementById("panic-sell-all-btn");
    if (!btn) return;
    btn.addEventListener("click", async () => {
        let openCount = 0;
        for (const [, t] of state.tokens) { if (t.buyConfirmed && !t.executedSell) openCount++; }
        if (openCount === 0) { alert("No active open positions."); return; }
        btn.disabled = true; btn.textContent = "Selling...";
        console.log(`[PANIC] Panic Sell All for ${openCount} positions`);
        try {
            const data = await executeSellAll();
            if (data.ok) {
                console.log("[PANIC] Sell All executed!");
                for (const [mint, t] of state.tokens) { if (t.buyConfirmed && !t.executedSell) { t.executedSell = true; updateRowExecStatus(mint, "sold", t.entryMc); } }
                alert("Panic Sell All completed!");
            } else alert("Panic Sell All failed: " + (data.error || "Unknown"));
        } catch (e) { console.error("[PANIC] Error:", e); alert("Error: " + e.message); }
        finally { btn.disabled = false; btn.textContent = "⚡ Sell All"; }
    });
}

// ═══════════════════════════════════════════════════════════════════════════════
//  CLIPBOARD DELEGATION
// ═══════════════════════════════════════════════════════════════════════════════

export function initCopyDelegation() {
    ["new-tokens-list"].forEach(listId => {
        const el = document.getElementById(listId);
        if (!el) return;
        el.addEventListener("click", function(e) {
            const target = e.target.closest("[data-copy-mint]");
            if (!target) return;
            e.stopPropagation();
            flashCopied(target);
            doCopy(target.dataset.copyMint);
        });
    });
    const removedListEl = document.getElementById("removed-tokens-list");
    if (removedListEl) {
        removedListEl.addEventListener("click", function(e) {
            const target = e.target.closest("[data-copy-mint]");
            if (!target) return; e.stopPropagation(); flashCopied(target); doCopy(target.dataset.copyMint);
        });
    }
}

// ═══════════════════════════════════════════════════════════════════════════════
//  ACTION BUTTONS (Export, Reset, Clear Console)
// ═══════════════════════════════════════════════════════════════════════════════

export function initActionButtons() {
    document.getElementById("export-csv")?.addEventListener("click", exportCSV);
    document.getElementById("export-wl")?.addEventListener("click", exportWinnersLosers);
    document.getElementById("reset-data")?.addEventListener("click", () => {
        if (!confirm("Reset all session data? Page will reload.")) return;
        localStorage.removeItem("pumpfun_session_v2");
        localStorage.removeItem("pumpfun_token_log_v2");
        location.reload();
    });
    document.getElementById("clear-console")?.addEventListener("click", () => {
        const el = document.getElementById("console-log");
        if (el) el.innerHTML = "";
    });
}

/**
 * The Dev Share column becomes Current MCap only in the narrow sidebar.
 * Called whenever the chart opens/closes, so the switch never waits for a tick.
 */
export function refreshDevColumn() {
    const header = document.querySelector(".col-dev");
    if (header) header.textContent = "Dev Share";
    document.querySelectorAll(".token-row[data-mint]").forEach((row) => {
        const token = state.tokens.get(row.dataset.mint);
        const cell = row.querySelector(".devshare");
        if (!token || !cell) return;
        cell.innerHTML = formatDevShare(token);
    });
}

// the chart opening/closing changes which value this column shows
document.addEventListener("pfl:layout", (event) => {
    layoutOpen = !!(event.detail && event.detail.open);
    try { refreshDevColumn(); } catch (e) { /* ignore */ }
});

// Buy from the list: open the chart first, then send a market order.
window.handleRowBuy = async function (mint) {
    const token = state.tokens.get(mint);
    if (!token) return;
    if (!confirm(`Buy ${token.symbol} now?\n\nThis opens the chart and sends a market order from the bot wallet.`)) return;

    try {
        const { openTokenDetail } = await import("./detail.js");
        openTokenDetail(mint);
    } catch (e) { /* chart is cosmetic here */ }

    try {
        const data = await executeBuy(mint, token.symbol, token.mc);
        if (data && (data.ok || data.signature)) {
            console.log(`[BUY] ${token.symbol} sent: ${data.signature || "ok"}`);
            updateRowExecStatus(mint, "bought", token.entryMc);
            // status update may reset flags, so set them last
            token.buyConfirmed = true;
            token.executedSell = false;
            window.__state = state;
            const row = document.getElementById(`token-${mint}`);
            const cell = row && row.querySelector(".col-action");
            if (cell) cell.innerHTML = renderActionButton(mint, token);
        } else {
            console.warn(`[BUY] ${token.symbol} rejected:`, data);
            alert(`Buy failed: ${(data && data.error) || "unknown error"}`);
        }
    } catch (err) {
        console.error("[BUY] error", err);
        alert(`Buy failed: ${err && err.message ? err.message : err}`);
    }
};
