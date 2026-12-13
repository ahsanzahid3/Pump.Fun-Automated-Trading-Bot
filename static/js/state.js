/**
 * state.js — Shared mutable runtime state.
 * Export a single mutable object so `import { state }` consumers can
 * assign properties directly (not possible with `export let` + `import * as`).
 *
 * Mutator functions are attached to `state` as well as exported as named
 * exports, so all existing call sites work with just the import change.
 *
 * Usage:
 *   import { state } from "./state.js";
 *   state.pruneDropThreshold = 5000;   // ✅ mutable object property
 *   state.setAppMode("execute");        // ✅ function on the object
 */

import { DEFAULT_PRUNE, DEFAULT_EXEC, METER_DEFAULTS, METER_COUNT, CUTOFF_24H, LOG_KEY, METERS_KEY } from "./config.js";

// ── The Singleton State Object ───────────────────────────────────────────────
// All runtime state lives as mutable properties on this object.
export const state = {};

// ── Token Map & Filters ──────────────────────────────────────────────────────
state.tokens        = new Map();
state.blacklisted   = new Set();
state.activeFilters = new Set();
state.filterMode    = "current";   // "current" | "ath"

// ── App Mode ─────────────────────────────────────────────────────────────────
state.appMode = "monitor";        // "monitor" | "manual" | "execute"

// ── Configurable Settings ────────────────────────────────────────────────────
state.pruneDropThreshold = DEFAULT_PRUNE.dropThreshold;
state.pruneDropTimeout   = DEFAULT_PRUNE.dropTimeout;
state.prune5kTimeout     = DEFAULT_PRUNE.timeout5k;

state.execEntryMc        = DEFAULT_EXEC.entryMc;
state.execTargetMc       = DEFAULT_EXEC.targetMc;
state.execStopLossPct    = DEFAULT_EXEC.stopLossPct;
state.execProfitPct      = DEFAULT_EXEC.profitPct;
state.execTrailAfterTp   = DEFAULT_EXEC.trailAfterTp;
state.execBuyDelay       = DEFAULT_EXEC.buyDelay;
state.execBuyAmountSol   = DEFAULT_EXEC.buyAmountSol;
state.socialRequirement  = DEFAULT_EXEC.socialReq;

// ── Timeframe ────────────────────────────────────────────────────────────────
state.activeTfHours = 1;

// ── Token Log & Removed ──────────────────────────────────────────────────────
state.tokenLog          = [];
state.removedTokensList = [];
state.lastBackendLogId  = 0;

// ── 8× Profitability Meters ──────────────────────────────────────────────────
state.meterConfigs = [];

// ── Mutator Functions ────────────────────────────────────────────────────────

function setFilterMode(mode) { state.filterMode = mode; }
function toggleFilter(idx) {
    const next = new Set(state.activeFilters);
    if (next.has(idx)) next.delete(idx); else next.add(idx);
    state.activeFilters = next;
}
function clearFilters() { state.activeFilters = new Set(); }
function setAppMode(mode) { state.appMode = mode; }
function setPruneSettings(dt, dto, t5k) {
    if (dt  != null) state.pruneDropThreshold = dt;
    if (dto != null) state.pruneDropTimeout   = dto;
    if (t5k != null) state.prune5kTimeout     = t5k;
}
function setExecSettings(s) {
    if (s.entryMc      != null) state.execEntryMc      = s.entryMc;
    if (s.targetMc     != null) state.execTargetMc     = s.targetMc;
    if (s.stopLossPct  != null) state.execStopLossPct  = s.stopLossPct;
    if (s.profitPct    != null) state.execProfitPct    = s.profitPct;
    if (s.trailAfterTp != null) state.execTrailAfterTp = s.trailAfterTp;
    if (s.buyDelay     != null) state.execBuyDelay     = s.buyDelay;
    if (s.buyAmountSol != null) state.execBuyAmountSol = s.buyAmountSol;
    if (s.socialReq    != null) state.socialRequirement = s.socialReq;
}
function resetExecSettingsToDefaults() {
    state.pruneDropThreshold = DEFAULT_PRUNE.dropThreshold;
    state.pruneDropTimeout   = DEFAULT_PRUNE.dropTimeout;
    state.prune5kTimeout     = DEFAULT_PRUNE.timeout5k;
    state.execEntryMc        = DEFAULT_EXEC.entryMc;
    state.execTargetMc       = DEFAULT_EXEC.targetMc;
    state.execStopLossPct    = DEFAULT_EXEC.stopLossPct;
    state.execProfitPct      = DEFAULT_EXEC.profitPct;
    state.execTrailAfterTp   = DEFAULT_EXEC.trailAfterTp;
    state.execBuyDelay       = DEFAULT_EXEC.buyDelay;
    state.execBuyAmountSol   = DEFAULT_EXEC.buyAmountSol;
    state.socialRequirement  = DEFAULT_EXEC.socialReq;
}
function setActiveTfHours(h) { state.activeTfHours = h; }
function loadTokenLog() {
    try {
        const raw = localStorage.getItem(LOG_KEY);
        if (!raw) { state.tokenLog = []; return; }
        const cutoff = CUTOFF_24H();
        state.tokenLog = JSON.parse(raw).filter(e => new Date(e.firstSeen).getTime() > cutoff);
    } catch { state.tokenLog = []; }
}
function persistTokenLog() {
    try { localStorage.setItem(LOG_KEY, JSON.stringify(state.tokenLog)); }
    catch { /* storage full */ }
}
function loadMeterConfigs() {
    try {
        const raw = localStorage.getItem(METERS_KEY);
        if (raw) {
            const parsed = JSON.parse(raw);
            if (Array.isArray(parsed) && parsed.length === METER_COUNT) {
                state.meterConfigs = parsed;
                return;
            }
        }
    } catch {}
    state.meterConfigs = METER_DEFAULTS.map(d => ({ ...d }));
}
function saveMeterConfigs() {
    try { localStorage.setItem(METERS_KEY, JSON.stringify(state.meterConfigs)); } catch {}
}

// ── Attach to `state` so consumers can call state.toggleFilter(), etc. ───────
state.setFilterMode           = setFilterMode;
state.toggleFilter            = toggleFilter;
state.clearFilters            = clearFilters;
state.setAppMode              = setAppMode;
state.setPruneSettings        = setPruneSettings;
state.setExecSettings         = setExecSettings;
state.resetExecSettingsToDefaults = resetExecSettingsToDefaults;
state.setActiveTfHours        = setActiveTfHours;
state.loadTokenLog            = loadTokenLog;
state.persistTokenLog         = persistTokenLog;
state.loadMeterConfigs        = loadMeterConfigs;
state.saveMeterConfigs        = saveMeterConfigs;

// ── Named Exports (for files that import them directly) ──────────────────────
export {
    setFilterMode,
    toggleFilter,
    clearFilters,
    setAppMode,
    setPruneSettings,
    setExecSettings,
    resetExecSettingsToDefaults,
    setActiveTfHours,
    loadTokenLog,
    persistTokenLog,
    loadMeterConfigs,
    saveMeterConfigs,
};

// debug/automation hook: read-only view of the live board
window.__state = state;
