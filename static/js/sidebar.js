/**
 * sidebar.js — Sidebar price-range bucket rendering & stats counters.
 * Extracted to avoid circular imports between main.js and tokens.js.
 */

import { state } from "./state.js";
import { PRICE_RANGES } from "./config.js";
import { formatUsd } from "./ui.js";

export function updateSidebar() {
    const rangeBucketsEl = document.getElementById("range-buckets");
    if (!rangeBucketsEl) return;

    const buckets = PRICE_RANGES.map(r => ({ ...r, count: 0, bestAth: 0 }));
    for (const [, token] of state.tokens) {
        const val = state.filterMode === "ath" ? token.ath : token.mc;
        const idx = PRICE_RANGES.findIndex(r => val >= r.min && val < r.max);
        if (idx >= 0) {
            buckets[idx].count++;
            if (token.ath > buckets[idx].bestAth) buckets[idx].bestAth = token.ath;
        }
    }
    rangeBucketsEl.innerHTML = buckets.map((b, idx) => {
        const isActive = state.activeFilters.has(idx);
        return `<div class="range-bucket${isActive ? " filter-active" : ""}" style="--bucket-color:${b.color};--bucket-rgb:${b.rgb}">
            <div class="range-label">${b.label}</div>
            <div class="range-stats">
                <div><div class="range-count">${b.count}</div><div class="range-count-label">tokens</div></div>
                <div class="range-ath">
                    <span class="range-ath-label">Best ATH</span>
                    <span class="range-ath-value">${b.bestAth > 0 ? formatUsd(b.bestAth) : "—"}</span>
                </div>
            </div>
        </div>`;
    }).join("");
}

export function updateStats() {
    const activeEl = document.getElementById("active-tokens-count");
    const blacklistEl = document.getElementById("blacklisted-count");
    if (activeEl) activeEl.textContent = state.tokens.size;
    if (blacklistEl) blacklistEl.textContent = state.blacklisted.size;
}
