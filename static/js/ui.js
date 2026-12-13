/**
 * ui.js — General-purpose utility helpers used across all modules.
 */

// ── Formatting ───────────────────────────────────────────────────────────────
export function formatUsd(val) {
    if (!val || val <= 0) return "—";
    if (val >= 1_000_000) return `$${(val / 1_000_000).toFixed(2)}M`;
    if (val >= 1_000)     return `$${(val / 1_000).toFixed(1)}k`;
    return `$${val.toFixed(0)}`;
}

export function formatDuration(ms) {
    if (ms < 60_000)    return `${Math.round(ms / 1000)}s`;
    if (ms < 3_600_000) return `${Math.round(ms / 60_000)}m`;
    return `${(ms / 3_600_000).toFixed(1)}h`;
}

export function calcChange(current, previous) {
    if (!previous || previous === 0 || current === previous) return null;
    const pct = ((current - previous) / previous) * 100;
    if (Math.abs(pct) < 0.05) return null;
    return { text: `${pct > 0 ? "+" : ""}${pct.toFixed(1)}%`, dir: pct > 0 ? "up" : "down" };
}

export function hexToRgba(hex, alpha) {
    const r = parseInt(hex.slice(1, 3), 16);
    const g = parseInt(hex.slice(3, 5), 16);
    const b = parseInt(hex.slice(5, 7), 16);
    return `rgba(${r},${g},${b},${alpha})`;
}

export function isoNow() {
    return new Date().toISOString();
}

export function delay(ms) {
    return new Promise(res => setTimeout(res, ms));
}

// ── UTC+5 Time Slot Helpers ──────────────────────────────────────────────────
import { UTC5_OFFSET_MS, TIME_SLOTS } from "./config.js";

export function getUtc5Slot(ts) {
    return Math.floor(new Date(ts + UTC5_OFFSET_MS).getUTCHours() / 3);
}
export function getUtc5SlotLabel(i) {
    return TIME_SLOTS[i] ?? "?";
}

// ── Clipboard ────────────────────────────────────────────────────────────────
export function doCopy(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).catch(() => execCommandCopy(text));
    } else {
        execCommandCopy(text);
    }
}

function execCommandCopy(text) {
    try {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.style.cssText = "position:fixed;top:0;left:0;width:1px;height:1px;opacity:0;pointer-events:none";
        document.body.appendChild(ta);
        ta.focus(); ta.select();
        document.execCommand("copy");
        document.body.removeChild(ta);
    } catch {}
}

export function flashCopied(el) {
    if (el.classList.contains("mint")) {
        const original = el.textContent;
        const origColor = el.style.color;
        el.textContent = "✓  Copied!";
        el.style.color = "#4ade80";
        el.style.fontWeight = "700";
        setTimeout(() => {
            el.textContent = original;
            el.style.color = origColor;
            el.style.fontWeight = "";
        }, 1200);
        return;
    }
    const origColor = el.style.color;
    el.style.transition = "color 0.1s ease";
    el.style.color = "#4ade80";
    setTimeout(() => { el.style.color = origColor; }, 700);
}

// ── Download CSV Blob ────────────────────────────────────────────────────────
export function downloadCsv(content, filename) {
    const blob = new Blob([content], { type: "text/csv;charset=utf-8;" });
    const url  = URL.createObjectURL(blob);
    const a    = Object.assign(document.createElement("a"), { href: url, download: filename });
    document.body.appendChild(a); a.click(); document.body.removeChild(a);
    URL.revokeObjectURL(url);
}
