/**
 * console.js — Console log interceptor and backend log polling.
 * Overrides console.log/warn/error to also write to the in-page console.
 */

import { API_BASE, BACKEND_LOG_MS } from "./config.js";

// Re-export as mutable
export let backendLogId = 0;

// ── In-Page Console ──────────────────────────────────────────────────────────
export function logToConsole(message, type = "info") {
    const consoleLogEl = document.getElementById("console-log");
    if (!consoleLogEl) return;

    const timeStr = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    const line = document.createElement("div");

    let prefix = "[INFO]";
    if (type === "error" || /error|failed/i.test(message)) {
        prefix = "❌ [ERROR]";
        type = "error";
    } else if (type === "warning") {
        prefix = "⚠️ [WARN]";
    } else if (type === "success" || /confirmed|✓|LIVE|Connected|\[BUY|\[SELL|🟢/.test(message)) {
        prefix = "🟢 [SUCCESS]";
        type = "success";
    }

    line.className = `console-line line-${type}`;
    line.textContent = `${timeStr} ${prefix} ${message}`;
    consoleLogEl.appendChild(line);

    while (consoleLogEl.children.length > 100) {
        consoleLogEl.removeChild(consoleLogEl.firstChild);
    }
    consoleLogEl.scrollTop = consoleLogEl.scrollHeight;
}

// ── Override console methods ─────────────────────────────────────────────────
export function installConsoleOverride() {
    const originalLog   = console.log.bind(console);
    const originalWarn  = console.warn.bind(console);
    const originalError = console.error.bind(console);

    console.log = function(...args) {
        originalLog(...args);
        logToConsole(args.map(a => typeof a === 'object' ? JSON.stringify(a) : String(a)).join(' '), "info");
    };
    console.warn = function(...args) {
        originalWarn(...args);
        logToConsole(args.map(a => typeof a === 'object' ? JSON.stringify(a) : String(a)).join(' '), "warning");
    };
    console.error = function(...args) {
        originalError(...args);
        logToConsole(args.map(a => typeof a === 'object' ? JSON.stringify(a) : String(a)).join(' '), "error");
    };
}

// ── Backend Log Polling ──────────────────────────────────────────────────────
export async function pollBackendLogs() {
    try {
        const res = await fetch(`${API_BASE}/api/backend-logs?since=${backendLogId}`);
        if (res.ok) {
            const data = await res.json();
            if (data.logs && data.logs.length > 0) {
                data.logs.forEach(log => {
                    const level = log.level === "error" ? "error"
                        : log.level === "warning" ? "warning" : "info";
                    logToConsole(`[Backend${log.level === "error" ? " Error" : log.level === "warning" ? " Warn" : ""}] ${log.message}`, level);
                    backendLogId = Math.max(backendLogId, log.id);
                });
            }
        }
    } catch { /* silent */ }
}

export function startBackendLogPolling() {
    setInterval(pollBackendLogs, BACKEND_LOG_MS);
}
