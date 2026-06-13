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
    BATCH_SIZE, PRICE_RANGES, REMOVED_SYNC_MS,
} from "./config.js";
import { formatUsd, calcChange, hexToRgba, flashCopied, doCopy, delay } from "./ui.js";
import { logAdded, logMilestones, logRemoved, scheduleSaveSession, exportCSV, exportWinnersLosers } from "./session.js";
import { getCoin, executeBuy, executeSell, executeSellAll, validateMetadata, postRemoved, getRemoved, prewarm } from "./api.js";
import { updateProfitMeter, saveTradeToServer, updateMetersGrid } from "./profit.js";
import { updateSidebar, updateStats } from "./sidebar.js";

// ── DOM Refs (cached once) ────────────────────────────────────────────────────
const newTokensList    = document.getElementById("new-tokens-list");
const migrationsList   = document.getElementById("migrations-list");
const activeCountEl    = document.getElementById("active-tokens-count");
const blacklistCountEl = document.getElementById("blacklisted-count");
const inviewCountEl    = document.getElementById("inview-count");
const rangeBucketsEl   = document.getElementById("range-buckets");
const filterBtns       = document.querySelectorAll(".filter-btn");
const modeBtns         = document.querySelectorAll(".mode-btn");
const clearFiltersBtn  = document.getElementById("clear-filters");
const sidebarModeLabel = document.getElementById("sidebar-mode-label");
const execModeBtn      = document.getElementById("exec-mode-btn");
const modeBadgeEl      = document.getElementById("mode-badge");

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

function applyMode(mode) {
    state.setAppMode(mode);
    const isExec = mode === "execute";
    if (modeBadgeEl) {
        modeBadgeEl.textContent  = isExec ? "⚡ EXECUTE" : "● MONITOR";
        modeBadgeEl.className    = "mode-badge " + (isExec ? "mode-execute" : "mode-monitor");
    }
    if (execModeBtn) {
        execModeBtn.textContent  = isExec ? "Switch to Monitor" : "Switch to Execute";
        execModeBtn.className    = "exec-mode-btn " + (isExec ? "exec-active" : "exec-idle");
    }
    import("./settings.js").then(m => m.updateSidebarStrategyLabel()).catch(() => {});
}

export function initModeButton() {
    if (!execModeBtn) return;
    execModeBtn.addEventListener("click", async () => {
        const newMode = state.appMode === "monitor" ? "execute" : "monitor";
        if (newMode === "execute") {
            const lines = [];
            if (state.execTargetMc > 0) lines.push(`MC Target: sell at $${state.execTargetMc.toLocaleString()}`);
            if (state.execProfitPct > 0) lines.push(`Profit %: sell at +${state.execProfitPct}% gain`);
            if (lines.length === 0) lines.push("Trailing stop only");
            if (!confirm(
                `⚡ Switch to EXECUTE MODE?\n\nBuys: market cap ≥ $${state.execEntryMc.toLocaleString()}\n` +
                `Sells: ${lines.join(" or ")}\nStop loss: ${state.execStopLossPct}% trailing\n\n` +
                "Make sure your wallet has SOL."
            )) return;
        }
        const { setMode } = await import("./api.js");
        const data = await setMode(newMode);
        if (data?.ok) applyMode(data.mode);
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

export function initWebSocket() {
    const ws = new WebSocket(WS_URI);
    ws.onopen = () => {
        console.log("[WS] Connected");
        ws.send(JSON.stringify({ method: "subscribeNewToken" }));
        ws.send(JSON.stringify({ method: "subscribeRaydiumMigration" }));
    };
    ws.onmessage = async (event) => {
        const data = JSON.parse(event.data);
        if (!data.mint || state.blacklisted.has(data.mint) || state.tokens.has(data.mint)) return;
        if (!data.mint.endsWith("pump")) return;
        if (data.is_mayhem_mode === true || data.is_mayhem_mode === "true" || data.is_mayhem_mode === 1) return;

        if (data.initialBuy && parseFloat(data.initialBuy) > 450000000) {
            console.log(`[FILTER] Skipped ${data.symbol || data.mint} — Creator bought ${parseFloat(data.initialBuy).toLocaleString()} coins (> 450M)`);
            return;
        }

        const uri = (data.uri || "").trim();
        if (!uri) { console.log(`[FILTER] Skipped ${data.symbol || data.mint} — NO_URI`); return; }
        if (!uri.startsWith("https://ipfs.io/ipfs/")) {
            console.log(`[FILTER] Skipped ${data.symbol || data.mint} — non-IPFS URI: ${uri.slice(0, 60)}`);
            return;
        }
        try {
            const result = await validateMetadata(uri, data.mint, data.symbol || "?", data.symbol || "?", data.symbol || "?");
            if (!result.allowed) {
                console.log(`[FILTER] Skipped ${data.symbol || data.mint} — ${result.reason}: ${(result.detail || "").slice(0, 80)}`);
                return;
            }
        } catch {
            console.log(`[FILTER] Skipped ${data.symbol || data.mint} — backend unreachable`);
            return;
        }

        const type      = data.bondingCurveKey ? "new" : "migration";
        const initialMc = data.marketCapSol ? data.marketCapSol * 150 : 0;
        const now       = Date.now();
        const token = {
            symbol:              data.symbol || "?",
            mc:                  initialMc,
            ath:                 initialMc,
            type,
            createdAt:           now,
            lastPriceChangeTime: now,
            previousMc:          initialMc,
            hasCrossed5k:        false,
            milestones:          { crossed25k: null, crossed35k: null },
            executedBuy:         false,
            executedSell:        false,
            traderPublicKey:     data.traderPublicKey || "",
            solAmount:           data.solAmount || "",
        };
        state.tokens.set(data.mint, token);
        logAdded(data.mint, token);
        renderToken(data.mint);
        updateStats();
        updateInViewCount();
        updateSidebar();
        scheduleSaveSession();
    };
    ws.onclose = () => { console.log("[WS] Closed — reconnecting in 2s"); setTimeout(initWebSocket, 2000); };
    ws.onerror = () => ws.close();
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
    if (token.buyConfirmed && !token.executedSell) {
        const beLabel   = token.isBreakevenStop ? "BE ✓" : "BE";
        const beClass   = token.isBreakevenStop ? "manual-be-btn be-active" : "manual-be-btn";
        const beDisabled = token.isBreakevenStop ? "disabled" : "";
        return `<div class="action-buttons-wrapper">
            <button class="${beClass}" onclick="window.handleMoveToBreakeven('${mint}')" ${beDisabled}>${beLabel}</button>
            <button class="manual-sell-btn" onclick="window.handleManualSell('${mint}')">Sell</button>
        </div>`;
    }
    return `<span class="no-action">—</span>`;
}

export function renderToken(mint) {
    const token = state.tokens.get(mint);
    if (!token) return;
    const isHot = token.mc >= HOT_THRESHOLD;
    const row = document.createElement("div");
    row.className = `token-row ${getRangeClass(token.mc)}${tokenMatchesFilter(token) ? "" : " row-hidden"}`;
    row.id = `token-${mint}`;
    row.innerHTML = `
        <div class="col symbol copyable" data-copy-mint="${mint}" title="Copy contract address">
            ${token.symbol}${isHot ? '<span class="hot-badge">🔥 LIVE</span>' : ''}
        </div>
        <div class="col timer">${formatTimerText(token)}</div>
        <div class="col mc">${formatUsd(token.mc)}</div>
        <div class="col ath">${formatUsd(token.ath)}</div>
        <div class="col change neutral">—</div>
        <div class="col mint copyable" data-copy-mint="${mint}" title="Copy contract address">${mint}</div>
        <div class="col col-action">${renderActionButton(mint, token)}</div>
    `;
    const list = token.type === "new" ? newTokensList : migrationsList;
    if (list) list.prepend(row);
}

export function updateTokenUI(mint, flashType, change) {
    const token = state.tokens.get(mint);
    const row   = document.getElementById(`token-${mint}`);
    if (!token || !row) return;

    row.querySelector(".mc").textContent  = formatUsd(token.mc);
    row.querySelector(".ath").textContent = formatUsd(token.ath);

    const changeEl = row.querySelector(".change");
    if (change) { changeEl.textContent = change.text; changeEl.className = `col change ${change.dir}`; }
    else        { changeEl.textContent = "—"; changeEl.className = "col change neutral"; }

    const timerEl = row.querySelector(".timer");
    if (timerEl) timerEl.innerHTML = formatTimerText(token);

    const actionEl = row.querySelector(".col-action");
    if (actionEl) actionEl.innerHTML = renderActionButton(mint, token);

    const matches = tokenMatchesFilter(token);
    row.className = `token-row ${getRangeClass(token.mc)}${matches ? "" : " row-hidden"}`;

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

    if (flashType && matches) {
        row.classList.remove("flash-green", "flash-red");
        void row.offsetWidth;
        row.classList.add(flashType === "up" ? "flash-green" : "flash-red");
    }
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

window.handleMoveToBreakeven = function(mint) {
    const token = state.tokens.get(mint);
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

function sortTokens() {
    [newTokensList, migrationsList].forEach(listEl => {
        if (!listEl) return;
        const rows = Array.from(listEl.children);
        rows.sort((a, b) => {
            const mcA = state.tokens.get(a.id.replace("token-", ""))?.mc ?? 0;
            const mcB = state.tokens.get(b.id.replace("token-", ""))?.mc ?? 0;
            return mcB - mcA;
        });
        rows.forEach(row => listEl.appendChild(row));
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
    ["new-tokens-list", "migrations-list"].forEach(listId => {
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
