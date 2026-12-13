/**
 * session.js — Token log management, session persistence (save/load tokens from
 * localStorage), and CSV export functionality.
 */

import { SESSION_KEY, CUTOFF_24H } from "./config.js";
import { state } from "./state.js";
import { downloadCsv, getUtc5Slot, getUtc5SlotLabel, isoNow } from "./ui.js";
import { logTrade } from "./api.js";

// ── Token Log Helpers ────────────────────────────────────────────────────────
export function findActiveEntry(mint) {
    for (let i = state.tokenLog.length - 1; i >= 0; i--) {
        if (state.tokenLog[i].mint === mint && state.tokenLog[i].status === "active") return state.tokenLog[i];
    }
    return null;
}

export function logAdded(mint, token) {
    if (findActiveEntry(mint)) return;
    state.tokenLog.push({
        symbol: token.symbol, mint, type: token.type,
        initialMc: token.mc, peakAth: token.ath, finalMc: "",
        firstSeen: isoNow(), lastSeen: isoNow(), status: "active", removalReason: "",
        milestone25k: null, milestone35k: null,
    });
    state.persistTokenLog();
}

export function logMilestones(mint, token) {
    const e = findActiveEntry(mint);
    if (!e) return;
    const m = token.milestones;
    if (!e.milestone25k && m?.crossed25k) e.milestone25k = new Date(m.crossed25k).toISOString();
    if (!e.milestone35k && m?.crossed35k) e.milestone35k = new Date(m.crossed35k).toISOString();
}

export function logRemoved(mint, token, reason) {
    const e = findActiveEntry(mint);
    if (!e) return;
    e.finalMc = token.mc;
    e.peakAth = Math.max(e.peakAth, token.ath);
    e.lastSeen = isoNow();
    e.status = "removed";
    e.removalReason = reason;
    logMilestones(mint, token);
    state.persistTokenLog();
}

// ── Session Persistence ──────────────────────────────────────────────────────
let _sessionSaveTimer = null;

export function scheduleSaveSession() {
    clearTimeout(_sessionSaveTimer);
    _sessionSaveTimer = setTimeout(saveSession, 1500);
}

export function saveSession() {
    try {
        localStorage.setItem(SESSION_KEY, JSON.stringify({
            tokens:      Array.from(state.tokens.entries()),
            blacklisted: Array.from(state.blacklisted),
            savedAt:     Date.now(),
        }));
    } catch (e) { console.warn("[SESSION] Save failed:", e); }
}

export function loadSession() {
    try {
        const raw = localStorage.getItem(SESSION_KEY);
        if (!raw) return;
        const s = JSON.parse(raw);
        const cutoff = CUTOFF_24H();
        for (const mint of (s.blacklisted || [])) state.blacklisted.add(mint);
        for (const [mint, token] of (s.tokens || [])) {
            if (!mint.endsWith("pump")) continue;
            if (state.blacklisted.has(mint)) continue;
            if ((token.createdAt || 0) < cutoff) continue;
            if (!token.milestones) token.milestones = { crossed25k: null, crossed35k: null };
            if (token.hasCrossed5k === undefined) token.hasCrossed5k = token.mc >= 5_000;
            token.below5kSince    = token.hasCrossed5k ? null : (token.below5kSince || token.createdAt);
            token.belowLimitSince = token.belowLimitSince ?? null;
            state.tokens.set(mint, token);
        }
        console.log(`[SESSION] Restored ${state.tokens.size} tokens, ${state.blacklisted.size} blacklisted`);
    } catch (e) { console.warn("[SESSION] Load failed:", e); }
}

// ── CSV Export ───────────────────────────────────────────────────────────────
export function exportCSV() {
    for (const [mint, token] of state.tokens) {
        const e = findActiveEntry(mint);
        if (e) { e.peakAth = Math.max(e.peakAth, token.ath); e.lastSeen = isoNow(); logMilestones(mint, token); }
    }
    state.persistTokenLog();

    const headers = ["Symbol","Mint","Type","Initial MC","Peak ATH","Final MC","First Seen","Last Seen","Status","Removal Reason","Hit $25k At","Hit $35k At"];
    const rows = state.tokenLog.map(e =>
        [e.symbol, e.mint, e.type, e.initialMc, e.peakAth, e.finalMc, e.firstSeen, e.lastSeen, e.status, e.removalReason, e.milestone25k || "", e.milestone35k || ""]
            .map(v => `"${String(v ?? "").replace(/"/g, '""')}"`).join(",")
    );
    downloadCsv([headers.join(","), ...rows].join("\n"), `pumpfun_tokens_${new Date().toISOString().slice(0,10)}.csv`);
}

export function exportWinnersLosers() {
    for (const [mint, token] of state.tokens) {
        const e = findActiveEntry(mint);
        if (e) { e.peakAth = Math.max(e.peakAth, token.ath); e.lastSeen = isoNow(); logMilestones(mint, token); }
    }
    state.persistTokenLog();

    const seenMints = new Set();
    const rows = [];
    function addRow(symbol, mint, result, ath, hit25k, hit35k, slot) {
        if (seenMints.has(mint)) return;
        seenMints.add(mint);
        rows.push([symbol, mint, result, ath, hit25k, hit35k, slot]
            .map(v => `"${String(v ?? "").replace(/"/g, '""')}"`).join(","));
    }

    for (const e of state.tokenLog) {
        const m25 = e.milestone25k ? new Date(e.milestone25k).getTime() : null;
        if (!m25) continue;
        addRow(e.symbol, e.mint, e.milestone35k ? "Winner" : (e.status === "removed" ? "Loser" : "Pending"),
            e.peakAth || "", e.milestone25k, e.milestone35k || "", getUtc5SlotLabel(getUtc5Slot(m25)));
    }
    for (const [mint, token] of state.tokens) {
        const m = token.milestones;
        if (!m?.crossed25k) continue;
        addRow(token.symbol, mint, m.crossed35k ? "Winner" : "Pending", token.ath || "",
            new Date(m.crossed25k).toISOString(), m.crossed35k ? new Date(m.crossed35k).toISOString() : "",
            getUtc5SlotLabel(getUtc5Slot(m.crossed25k)));
    }
    if (rows.length === 0) { alert("No winners or losers to export yet."); return; }
    downloadCsv([["Symbol","Mint","Result","ATH","Hit $25k At","Hit $35k At","Time Slot (UTC+5)"].join(","), ...rows].join("\n"),
        `pumpfun_winners_losers_${new Date().toISOString().slice(0,10)}.csv`);
}
