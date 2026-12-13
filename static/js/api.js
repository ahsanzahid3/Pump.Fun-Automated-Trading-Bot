/**
 * api.js — Centralized HTTP fetch wrappers for all backend endpoints.
 * Every network call lives here; feature modules import and call these.
 */

import { API_BASE } from "./config.js";

async function _fetch(path, options = {}) {
    const resp = await fetch(`${API_BASE}${path}`, {
        headers: { "Content-Type": "application/json", ...options.headers },
        ...options,
    });
    return resp.json();
}

// ── Mode ─────────────────────────────────────────────────────────────────────
export function getMode() {
    return _fetch("/api/mode");
}
export function setMode(mode) {
    return _fetch("/api/mode", {
        method: "POST",
        body: JSON.stringify({ mode }),
    });
}

// ── Coin / Price ─────────────────────────────────────────────────────────────
export function getCoin(mint) {
    return fetch(`${API_BASE}/api/coin/${mint}`).then(r => r.json());
}

// ── Settings ─────────────────────────────────────────────────────────────────
export function getSettings() {
    return _fetch("/api/settings");
}
export function saveSettings(payload) {
    return _fetch("/api/settings", {
        method: "POST",
        body: JSON.stringify(payload),
    });
}

// ── Wallet ───────────────────────────────────────────────────────────────────
export function getWallet() {
    return _fetch("/api/wallet");
}

// ── Positions ────────────────────────────────────────────────────────────────
export function getPositions() {
    return _fetch("/api/positions");
}

// ── Execute Buy ──────────────────────────────────────────────────────────────
export function executeBuy(mint, symbol, mc) {
    return _fetch("/api/execute-buy", {
        method: "POST",
        body: JSON.stringify({ mint, symbol, mc }),
    });
}

// ── Execute Sell ─────────────────────────────────────────────────────────────
export function executeSell(mint, mc) {
    return _fetch("/api/execute-sell", {
        method: "POST",
        body: JSON.stringify({ mint, mc }),
    });
}

// ── Execute Sell All (Panic) ─────────────────────────────────────────────────
export function executeSellAll() {
    return _fetch("/api/execute-sell-all", { method: "POST" });
}

// ── Validate Metadata ────────────────────────────────────────────────────────
export function validateMetadata(uri, mint, symbol, coinName, coinSymbol) {
    return _fetch("/api/validate-metadata", {
        method: "POST",
        body: JSON.stringify({ uri, mint, symbol, coin_name: coinName, coin_symbol: coinSymbol }),
    });
}

// ── Log Trade ────────────────────────────────────────────────────────────────
export function logTrade(payload) {
    return _fetch("/api/log-trade", {
        method: "POST",
        body: JSON.stringify(payload),
    });
}

// ── Removed Tokens ───────────────────────────────────────────────────────────
export function getRemoved() {
    return fetch(`${API_BASE}/api/removed`).then(r => r.json());
}
export function postRemoved(payload) {
    return _fetch("/api/removed", {
        method: "POST",
        body: JSON.stringify(payload),
    });
}

// ── Token Log (Lifecycle Snapshot) ───────────────────────────────────────────
export function getTokenLog() {
    return fetch(`${API_BASE}/api/token-log`).then(r => r.json());
}

// ── Prewarm ─────────────────────────────────────────────────────────────────
export function prewarm() {
    return _fetch("/api/prewarm");
}

// ── Bounty Tokens ────────────────────────────────────────────────────────────
export function getBountyTokens() {
    return fetch(`${API_BASE}/api/bounty-tokens`).then(r => r.json());
}

export function hasBounty(mint) {
    return fetch(`${API_BASE}/api/has-bounty?mint=${encodeURIComponent(mint)}`).then(r => r.json());
}
