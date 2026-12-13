/**
 * profit.js — Profitability visualizations: sidebar meter, winners/losers,
 * time slots, and the 8× configurable meters grid.
 */

import { state } from "./state.js";
import { PRICE_RANGES, METER_COUNT, METER_DEFAULTS } from "./config.js";
import { formatUsd, formatDuration, getUtc5Slot, getUtc5SlotLabel } from "./ui.js";
import { findActiveEntry, logMilestones } from "./session.js";
import { logTrade } from "./api.js";

// ── Sidebar Profitability Meter ───────────────────────────────────────────────
export function updateProfitMeter() {
    const cutoff = Date.now() - state.activeTfHours * 3_600_000;
    let entered25k = 0, reached35k = 0, totalTimeMs = 0, countTimed = 0;
    const seenMints = new Set();

    function processEntry(mint, m25kTs, m35kTs) {
        if (!m25kTs || m25kTs < cutoff || seenMints.has(mint)) return;
        seenMints.add(mint); entered25k++;
        if (m35kTs) { reached35k++; totalTimeMs += m35kTs - m25kTs; countTimed++; }
    }

    for (const [mint, token] of state.tokens) {
        const m = token.milestones;
        if (m) processEntry(mint, m.crossed25k, m.crossed35k);
    }
    for (const e of state.tokenLog) {
        const m25 = e.milestone25k ? new Date(e.milestone25k).getTime() : null;
        const m35 = e.milestone35k ? new Date(e.milestone35k).getTime() : null;
        processEntry(e.mint, m25, m35);
    }

    document.getElementById("p-entered").textContent  = entered25k || "—";
    document.getElementById("p-wins").textContent     = entered25k > 0 ? reached35k : "—";
    document.getElementById("p-winrate").textContent  = entered25k > 0 ? `${Math.round((reached35k / entered25k) * 100)}%` : "—";
    document.getElementById("p-avgtime").textContent  = countTimed > 0 ? formatDuration(totalTimeMs / countTimed) : "—";

    updateWinnersLosers();
    updateTimeSlots();
}

// ── Winners & Losers ──────────────────────────────────────────────────────────
function updateWinnersLosers() {
    const el         = document.getElementById("wl-list");
    const subtitleEl = document.getElementById("wl-subtitle");
    if (!el) return;
    const cutoff  = Date.now() - state.activeTfHours * 3_600_000;
    if (subtitleEl) subtitleEl.textContent = state.activeTfHours === 1 ? "Last 1H" : `Last ${state.activeTfHours}H`;

    const entries = [];
    const seen    = new Set();

    for (const [mint, token] of state.tokens) {
        const m = token.milestones;
        if (!m?.crossed25k || m.crossed25k < cutoff || seen.has(mint)) continue;
        seen.add(mint);
        entries.push({ symbol: token.symbol, mint, result: m.crossed35k ? "winner" : "pending", ts: m.crossed25k });
    }
    for (const e of state.tokenLog) {
        const m25 = e.milestone25k ? new Date(e.milestone25k).getTime() : null;
        if (!m25 || m25 < cutoff || seen.has(e.mint)) continue;
        seen.add(e.mint);
        if (e.milestone35k) entries.push({ symbol: e.symbol, mint: e.mint, result: "winner", ts: m25 });
        else if (e.status === "removed") entries.push({ symbol: e.symbol, mint: e.mint, result: "loser", ts: m25 });
    }

    entries.sort((a, b) => b.ts - a.ts);
    if (entries.length === 0) {
        el.innerHTML = `<div class="wl-empty">No trades yet in this window.</div>`;
        return;
    }
    el.innerHTML = entries.map(e => {
        const isWin  = e.result === "winner";
        const shortM = e.mint.slice(0, 4) + "…" + e.mint.slice(-6);
        return `<div class="wl-entry ${isWin ? "wl-win" : "wl-loss"}">
            <span class="wl-icon">${isWin ? "✓" : "✗"}</span>
            <div class="wl-info">
                <span class="wl-symbol">${e.symbol}</span>
                <span class="wl-mint">${shortM}</span>
            </div>
            <span class="wl-time">${getUtc5SlotLabel(getUtc5Slot(e.ts))}</span>
        </div>`;
    }).join("");
}

// ── Time Slots (UTC+5) ────────────────────────────────────────────────────────
function updateTimeSlots() {
    const el = document.getElementById("time-slots-list");
    if (!el) return;
    const slots = Array.from({ length: 8 }, () => ({ wins: 0, losses: 0 }));
    const seen  = new Set();
    const curr  = getUtc5Slot(Date.now());

    for (const [mint, token] of state.tokens) {
        const m = token.milestones;
        if (!m?.crossed25k || seen.has(mint)) continue;
        seen.add(mint);
        if (m.crossed35k) slots[getUtc5Slot(m.crossed25k)].wins++;
    }
    for (const e of state.tokenLog) {
        const m25 = e.milestone25k ? new Date(e.milestone25k).getTime() : null;
        if (!m25 || seen.has(e.mint)) continue;
        seen.add(e.mint);
        const s = getUtc5Slot(m25);
        if (e.milestone35k) slots[s].wins++;
        else if (e.status === "removed") slots[s].losses++;
    }

    const TIME_SLOTS = ["12am–3am","3am–6am","6am–9am","9am–12pm","12pm–3pm","3pm–6pm","6pm–9pm","9pm–12am"];
    el.innerHTML = slots.map((s, i) => {
        const total = s.wins + s.losses;
        const rate  = total > 0 ? `${Math.round((s.wins / total) * 100)}%` : "—";
        return `<div class="ts-row${i === curr ? " ts-current" : ""}">
            <span class="ts-col ts-slot-label">${TIME_SLOTS[i]}</span>
            <span class="ts-col ts-wins">${s.wins   > 0 ? s.wins   : "—"}</span>
            <span class="ts-col ts-losses">${s.losses > 0 ? s.losses : "—"}</span>
            <span class="ts-col ts-rate">${rate}</span>
        </div>`;
    }).join("");
}

// ── Save trade to server ─────────────────────────────────────────────────────
export async function saveTradeToServer(payload) {
    try { await logTrade(payload); } catch (e) { console.warn("[TRADE] Could not save:", e); }
}

// ═══════════════════════════════════════════════════════════════════════════════
// 8× Profitability Meters
// ═══════════════════════════════════════════════════════════════════════════════

function calcMeterStats(entryKc, exitKc) {
    const entryMc = entryKc * 1000;
    const exitMc  = exitKc  * 1000;
    const cutoff  = Date.now() - state.activeTfHours * 3_600_000;
    let entered = 0, won = 0, totalTimeMs = 0, countTimed = 0;
    const seen = new Set();

    for (const [mint, token] of state.tokens) {
        if ((token.createdAt || 0) < cutoff || seen.has(mint)) continue;
        if (token.ath < entryMc) continue;
        seen.add(mint); entered++;
        if (token.ath >= exitMc) won++;
    }
    for (const e of state.tokenLog) {
        const firstSeen = new Date(e.firstSeen).getTime();
        if (firstSeen < cutoff || seen.has(e.mint)) continue;
        const peakAth = Math.max(e.peakAth || 0, e.initialMc || 0);
        if (peakAth < entryMc) continue;
        seen.add(e.mint); entered++;
        if (peakAth >= exitMc) {
            won++;
            if (e.milestone25k && e.milestone35k) {
                totalTimeMs += new Date(e.milestone35k).getTime() - new Date(e.milestone25k).getTime();
                countTimed++;
            }
        }
    }
    return {
        entered,
        won,
        winRate: entered > 0 ? won / entered : null,
        avgTime: countTimed > 0 ? formatDuration(totalTimeMs / countTimed) : "—",
    };
}

export function renderMetersGrid() {
    const grid = document.getElementById("meters-grid");
    if (!grid) return;
    grid.innerHTML = state.meterConfigs.map((cfg, i) => `
        <div class="meter-card" id="meter-card-${i}">
            <div class="meter-card-header">
                <span class="meter-card-title">Strategy #${i + 1}</span>
                <button class="meter-card-reset-btn" onclick="window.resetMeter(${i})" title="Reset to default">↺</button>
            </div>
            <div class="meter-inputs-row">
                <div class="meter-input-group">
                    <label>Entry ($k)</label>
                    <input type="number" id="meter-${i}-entry" value="${cfg.entry}" min="1" step="1" onchange="window.applyMeter(${i})">
                </div>
                <div class="meter-arrow">→</div>
                <div class="meter-input-group">
                    <label>Exit ($k)</label>
                    <input type="number" id="meter-${i}-exit" value="${cfg.exit}" min="1" step="1" onchange="window.applyMeter(${i})">
                </div>
            </div>
            <div class="profit-stats meter-stats">
                <div class="profit-stat"><span class="ps-label">Hit $${cfg.entry}k</span><span class="ps-value" id="meter-${i}-entered">—</span></div>
                <div class="profit-stat"><span class="ps-label">Hit $${cfg.exit}k</span><span class="ps-value ps-win" id="meter-${i}-wins">—</span></div>
                <div class="profit-stat"><span class="ps-label">Win Rate</span><span class="ps-value" id="meter-${i}-winrate">—</span></div>
                <div class="profit-stat"><span class="ps-label">Avg. Time</span><span class="ps-value" id="meter-${i}-avgtime">—</span></div>
            </div>
        </div>
    `).join("");
    updateMetersGrid();
}

export function updateMetersGrid() {
    if (!document.getElementById("meters-grid")) return;
    for (let i = 0; i < METER_COUNT; i++) {
        const cfg   = state.meterConfigs[i];
        const stats = calcMeterStats(cfg.entry, cfg.exit);
        const set   = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v; };
        set(`meter-${i}-entered`, stats.entered > 0 ? stats.entered : "—");
        set(`meter-${i}-wins`,    stats.entered > 0 ? stats.won     : "—");
        set(`meter-${i}-winrate`, stats.winRate !== null ? `${Math.round(stats.winRate * 100)}%` : "—");
        set(`meter-${i}-avgtime`, stats.avgTime);
    }
}

// Expose on window for inline onclick bindings in the dynamic HTML
window.applyMeter = function applyMeter(i) {
    const entryEl = document.getElementById(`meter-${i}-entry`);
    const exitEl  = document.getElementById(`meter-${i}-exit`);
    if (!entryEl || !exitEl) return;
    const entry = parseFloat(entryEl.value);
    const exit  = parseFloat(exitEl.value);
    if (!entry || !exit || exit <= entry) {
        alert("Exit MC must be greater than Entry MC.");
        entryEl.value = state.meterConfigs[i].entry;
        exitEl.value  = state.meterConfigs[i].exit;
        return;
    }
    state.meterConfigs[i] = { entry, exit };
    state.saveMeterConfigs();
    renderMetersGrid();
};

window.resetMeter = function resetMeter(i) {
    state.meterConfigs[i] = { ...METER_DEFAULTS[i] };
    state.saveMeterConfigs();
    renderMetersGrid();
};

export function resetAllMeters() {
    if (!confirm("Reset all 8 meters to defaults?")) return;
    state.meterConfigs = METER_DEFAULTS.map(d => ({ ...d }));
    state.saveMeterConfigs();
    renderMetersGrid();
}

// ── Timeframe button sync ─────────────────────────────────────────────────────
export function initTimeframeButtons() {
    const tfBtns = document.querySelectorAll(".tf-btn");
    tfBtns.forEach(btn => {
        btn.addEventListener("click", () => {
            document.querySelectorAll(`.tf-btn`).forEach(b => b.classList.remove("active"));
            document.querySelectorAll(`.tf-btn[data-tf='${btn.dataset.tf}']`).forEach(b => b.classList.add("active"));
            state.activeTfHours = parseInt(btn.dataset.tf, 10);
            updateProfitMeter();
            updateMetersGrid();
        });
    });
}
