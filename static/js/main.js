/**
 * main.js — Application bootstrap / entry point.
 *
 * Orchestrates the startup sequence:
 *   1. Load persisted state (session, settings, token log, meters)
 *   2. Initialize DOM event bindings (tabs, filters, buttons, settings)
 *   3. Start WebSocket ingestion
 *   4. Start polling loops (hot tokens, normal tokens, timers)
 *   5. Start background syncs (wallet, mode, positions, removed, backend logs)
 */

import "./config.js";
import { state, loadTokenLog, loadMeterConfigs } from "./state.js";
import { installConsoleOverride, startBackendLogPolling } from "./console.js";
import { loadLocalSettings, initSettingsUI, loadSettingsFromBackend, updateSidebarStrategyLabel } from "./settings.js";
import { loadSession } from "./session.js";
import { updateSidebar, updateStats } from "./sidebar.js";
import { initDetail } from "./detail.js";
import {
    initWebSocket, initPriceBroadcast, pollHotTokens, pollNormalTokens,
    startVisualTimers,
    initFilterButtons, initModeButton, initCopyDelegation, initActionButtons,
    initPanicSellAll, startRemovedTokensSync, startBountyTokenPolling,
    applyFiltersToDOM, updateInViewCount, syncModeFromServer,
} from "./tokens.js";
import { renderMetersGrid, initTimeframeButtons, resetAllMeters, updateProfitMeter, updateMetersGrid } from "./profit.js";
import { startWalletRefresh, startPositionSync, initWalletClipboard } from "./wallet.js";

// ── Bootstrap ────────────────────────────────────────────────────────────────
function bootstrap() {
    console.log("[BOOT] Pump.fun Terminal starting...");

    // 1. Override console to capture in-page logs
    installConsoleOverride();

    // 2. Load persisted state
    loadLocalSettings();
    loadSession();
    loadTokenLog();
    loadMeterConfigs();

    // 3. Initialize TAB SWITCHING — was missing from modular extraction
    document.querySelectorAll(".tab-btn").forEach(btn => {
        btn.addEventListener("click", function() {
            document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
            document.querySelectorAll(".tab-content").forEach(c => c.classList.remove("active"));
            this.classList.add("active");
            document.getElementById(this.dataset.tab).classList.add("active");
        });
    });

    // 4. Initialize DOM bindings
    initCopyDelegation();
    initFilterButtons();
    initModeButton();
    initSettingsUI();
    initTimeframeButtons();
    initActionButtons();
    initPanicSellAll();
    initDetail();
    initWalletClipboard();

    updateSidebarStrategyLabel();
    updateStats();
    updateInViewCount();
    updateSidebar();
    updateProfitMeter();

    // 5. Render 8× meters
    renderMetersGrid();
    const resetMetersBtn = document.getElementById("reset-all-meters-btn");
    if (resetMetersBtn) resetMetersBtn.addEventListener("click", resetAllMeters);

    // 6. Start WebSocket + Price Broadcast
    initWebSocket();
    initPriceBroadcast();

    // 7. Start polling loops
    setTimeout(pollHotTokens, 2000);
    setTimeout(pollNormalTokens, 2200);

    // 8. Visual timers
    startVisualTimers();

    // 9. Background syncs
    syncModeFromServer();
    startWalletRefresh();
    startPositionSync();
    startRemovedTokensSync();
    startBountyTokenPolling();
    startBackendLogPolling();
    setInterval(syncModeFromServer, 15000);

    // 10. Load settings from backend
    loadSettingsFromBackend();

    window.__booted = true;
    try { sessionStorage.removeItem("pf-boot-retries"); } catch (e) {}
    console.log("[BOOT] Pump.fun Terminal ready.");
}

// Module evaluation can finish after DOMContentLoaded has already fired (the
// runtime config is fetched with a top-level await), so handle both cases.
if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bootstrap);
} else {
    bootstrap();
}
