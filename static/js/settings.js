/**
 * settings.js — Settings panel UI binding, localStorage persistence,
 * and backend setting synchronization.
 */

import { DEFAULT_PRUNE, DEFAULT_EXEC } from "./config.js";
import { state } from "./state.js";
import { getSettings, saveSettings as apiSaveSettings } from "./api.js";

// ── Load pruning + exec settings from localStorage ──────────────────────────
export function loadLocalSettings() {
    try {
        const v = (k, def) => { const r = localStorage.getItem(k); return r !== null ? r : def; };

        state.pruneDropThreshold = parseInt(v("prune_drop_threshold",   state.pruneDropThreshold), 10);
        state.pruneDropTimeout   = parseInt(v("prune_drop_timeout",     state.pruneDropTimeout),   10);
        state.prune5kTimeout     = parseInt(v("prune_5k_timeout",       state.prune5kTimeout),     10);
        state.execEntryMc        = parseInt(v("exec_entry_mc",          state.execEntryMc),         10);
        state.execTargetMc       = parseInt(v("exec_target_mc",         state.execTargetMc),        10);
        state.execStopLossPct    = parseInt(v("exec_stop_loss_pct",     state.execStopLossPct),     10);
        state.execProfitPct      = parseInt(v("exec_profit_pct",        state.execProfitPct),       10);
        state.execTrailAfterTp   = parseFloat(v("exec_trail_after_tp",  state.execTrailAfterTp));
        state.socialRequirement  = v("exec_social_requirement",         state.socialRequirement);
        state.execBuyDelay       = parseInt(v("exec_buy_delay",         state.execBuyDelay),        10);
        state.execBuyAmountSol   = parseFloat(v("exec_buy_amount_sol",  state.execBuyAmountSol));
    } catch {}
}

export function updateSidebarStrategyLabel() {
    const el = document.getElementById("sidebar-profit-strategy");
    if (!el) return;
    const parts = [`Buy $${(state.execEntryMc / 1000).toFixed(0)}k`];
    if (state.execTargetMc > 0) parts.push(`→ Sell $${(state.execTargetMc / 1000).toFixed(0)}k`);
    if (state.execProfitPct > 0) {
        if (state.execTrailAfterTp > 0) parts.push(`→ +${state.execProfitPct}% then trail ${state.execTrailAfterTp}%`);
        else parts.push(`or +${state.execProfitPct}%`);
    }
    if (state.execTargetMc === 0 && state.execProfitPct === 0) parts.push("→ Trailing");
    parts.push(`· SL ${state.execStopLossPct}%`);
    el.textContent = parts.join(" ");
}

// ── Init Settings UI Panel ──────────────────────────────────────────────────
export function initSettingsUI() {
    const toggleBtn      = document.getElementById("toggle-settings-btn");
    const content        = document.getElementById("settings-content");

    // Collapse toggle
    if (toggleBtn && content) {
        toggleBtn.addEventListener("click", () => {
            const collapsed = content.classList.contains("collapsed");
            content.classList.toggle("collapsed");
            toggleBtn.querySelector(".arrow").textContent = collapsed ? "▲" : "▼";
        });
    }

    // Populate inputs from state
    const populate = () => {
        const setVal = (id, v) => { const el = document.getElementById(id); if (el) el.value = v; };
        setVal("prune-drop-threshold-input", state.pruneDropThreshold);
        setVal("prune-drop-timeout-input",   state.pruneDropTimeout);
        setVal("prune-5k-timeout-input",     state.prune5kTimeout);
        setVal("exec-entry-mc-input",        state.execEntryMc);
        setVal("exec-target-mc-input",       state.execTargetMc);
        setVal("exec-stop-loss-input",       state.execStopLossPct);
        setVal("exec-profit-pct-input",      state.execProfitPct);
        setVal("exec-trail-after-tp-input",  state.execTrailAfterTp);
        setVal("exec-buy-amount-input",      state.execBuyAmountSol);
        setVal("exec-buy-delay-input",       state.execBuyDelay);
        const socialEl = document.getElementById("social-requirement-select");
        if (socialEl) socialEl.value = state.socialRequirement;
    };
    populate();

    // Save button
    const saveBtn = document.getElementById("save-settings-btn");
    if (saveBtn) {
        saveBtn.addEventListener("click", async () => {
            try {
                const gi = (id) => document.getElementById(id);
                const gv = (id) => gi(id)?.value;

                state.pruneDropThreshold = parseInt(gv("prune-drop-threshold-input"), 10) || state.pruneDropThreshold;
                state.pruneDropTimeout   = parseInt(gv("prune-drop-timeout-input"),   10) || state.pruneDropTimeout;
                state.prune5kTimeout     = parseInt(gv("prune-5k-timeout-input"),     10) || state.prune5kTimeout;
                state.execEntryMc        = parseInt(gv("exec-entry-mc-input"),        10) || state.execEntryMc;
                state.execTargetMc       = parseInt(gv("exec-target-mc-input"),       10) || state.execTargetMc;
                state.execStopLossPct    = parseInt(gv("exec-stop-loss-input"),        10) || state.execStopLossPct;
                state.execProfitPct      = parseInt(gv("exec-profit-pct-input"),       10) || state.execProfitPct;
                state.execTrailAfterTp   = parseFloat(gv("exec-trail-after-tp-input"))  || 0;
                state.socialRequirement  = gv("social-requirement-select")             || state.socialRequirement;
                state.execBuyDelay       = parseInt(gv("exec-buy-delay-input"),        10) || 0;
                state.execBuyAmountSol   = parseFloat(gv("exec-buy-amount-input"))      || 0.007;

                // Persist to localStorage
                localStorage.setItem("prune_drop_threshold",  state.pruneDropThreshold);
                localStorage.setItem("prune_drop_timeout",    state.pruneDropTimeout);
                localStorage.setItem("prune_5k_timeout",      state.prune5kTimeout);
                localStorage.setItem("exec_entry_mc",         state.execEntryMc);
                localStorage.setItem("exec_target_mc",        state.execTargetMc);
                localStorage.setItem("exec_stop_loss_pct",    state.execStopLossPct);
                localStorage.setItem("exec_profit_pct",       state.execProfitPct);
                localStorage.setItem("exec_trail_after_tp",   state.execTrailAfterTp);
                localStorage.setItem("exec_social_requirement", state.socialRequirement);
                localStorage.setItem("exec_buy_delay",         state.execBuyDelay);
                localStorage.setItem("exec_buy_amount_sol",    state.execBuyAmountSol);

                // Push to backend
                const backendPayload = {
                    entry_mc_usd:      state.execEntryMc,
                    target_mc_usd:     state.execTargetMc,
                    target_profit_pct: state.execProfitPct,
                    trail_after_tp_pct: state.execTrailAfterTp,
                    stop_loss_pct:     state.execStopLossPct,
                    social_requirement: state.socialRequirement,
                    buy_delay_seconds:  state.execBuyDelay,
                    buy_amount_sol:     state.execBuyAmountSol,
                    jito_tip_sol:       parseFloat(gv("exec-jito-tip-input"))     || 0,
                    priority_fee_sol:   parseFloat(gv("exec-priority-fee-input")) || 0.00001,
                };
                try { await apiSaveSettings(backendPayload); } catch {}

                updateSidebarStrategyLabel();
                console.log(`[SETTINGS] Saved — Entry=$ ${state.execEntryMc.toLocaleString()}, Target=${state.execTargetMc > 0 ? "$" + state.execTargetMc.toLocaleString() : "trailing only"}, SL=${state.execStopLossPct}%, BuyDelay=${state.execBuyDelay}s`);
                alert("Settings applied successfully!");
                if (content) { content.classList.add("collapsed"); toggleBtn.querySelector(".arrow").textContent = "▼"; }
            } catch (e) {
                alert("Failed to save settings: " + e.message);
            }
        });
    }

    // Reset button
    const resetBtn = document.getElementById("reset-settings-btn");
    if (resetBtn) {
        resetBtn.addEventListener("click", () => {
            if (!confirm("Reset all settings to defaults?")) return;
            state.resetExecSettingsToDefaults();
            ["prune_drop_threshold","prune_drop_timeout","prune_5k_timeout",
             "exec_entry_mc","exec_target_mc","exec_stop_loss_pct","exec_profit_pct",
             "exec_trail_after_tp","exec_social_requirement","exec_buy_delay","exec_buy_amount_sol"]
                .forEach(k => localStorage.removeItem(k));
            populate();
            updateSidebarStrategyLabel();
            console.log("[SETTINGS] Reset to defaults");
            alert("Settings reset to defaults!");
        });
    }
}

// ── Load settings from backend on startup ───────────────────────────────────
export async function loadSettingsFromBackend() {
    try {
        const s = await getSettings();
        if (!s) return;
        state.execEntryMc      = s.entry_mc_usd       ?? state.execEntryMc;
        state.execTargetMc     = s.target_mc_usd      ?? state.execTargetMc;
        state.execStopLossPct  = s.stop_loss_pct      ?? state.execStopLossPct;
        state.execProfitPct    = s.target_profit_pct  ?? state.execProfitPct;
        state.execTrailAfterTp = s.trail_after_tp_pct ?? state.execTrailAfterTp;
        state.socialRequirement = s.social_requirement ?? state.socialRequirement;
        state.execBuyDelay     = s.buy_delay_seconds  ?? state.execBuyDelay;
        state.execBuyAmountSol = s.buy_amount_sol     ?? state.execBuyAmountSol;

        const setVal = (id, v) => { const el = document.getElementById(id); if (el && v != null) el.value = v; };
        setVal("exec-entry-mc-input",     s.entry_mc_usd);
        setVal("exec-target-mc-input",    s.target_mc_usd);
        setVal("exec-stop-loss-input",    s.stop_loss_pct);
        setVal("exec-profit-pct-input",   s.target_profit_pct);
        setVal("exec-trail-after-tp-input", s.trail_after_tp_pct);
        setVal("exec-buy-delay-input",    s.buy_delay_seconds);
        const socialEl = document.getElementById("social-requirement-select");
        if (socialEl && s.social_requirement) socialEl.value = s.social_requirement;
        setVal("exec-jito-tip-input",     s.jito_tip_sol);
        setVal("exec-priority-fee-input", s.priority_fee_sol);
        updateSidebarStrategyLabel();
    } catch { /* server not ready yet */ }
}
