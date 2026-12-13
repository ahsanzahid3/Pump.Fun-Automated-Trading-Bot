/**
 * wallet.js — Wallet data fetching, position sync, and wallet sidebar rendering.
 */

import { state } from "./state.js";
import { getWallet, getPositions } from "./api.js";
import { formatUsd, flashCopied, doCopy } from "./ui.js";
import { WALLET_REFRESH_MS, POSITION_SYNC_MS } from "./config.js";

// ── Wallet Refresh ──────────────────────────────────────────────────────────
export async function refreshWallet() {
    try {
        const d = await getWallet();
        if (!d) return;

        const setTxt = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v; };
        setTxt("wallet-sol",   d.sol_balance != null ? `${d.sol_balance.toFixed(4)} SOL` : "—");
        setTxt("wallet-usd",   d.usd_balance != null ? `$${d.usd_balance.toLocaleString()}` : "—");
        setTxt("wallet-price", d.sol_price   != null ? `SOL $${d.sol_price.toLocaleString()}` : "—");

        const pnlEl = document.getElementById("wallet-pnl");
        if (pnlEl && d.pnl_sol != null) {
            const sign = d.pnl_sol >= 0 ? "+" : "";
            pnlEl.textContent = `${sign}${d.pnl_sol.toFixed(4)} SOL  (${sign}$${d.pnl_usd.toFixed(2)})`;
            pnlEl.className = "wallet-pnl-value " + (d.pnl_sol >= 0 ? "pnl-pos" : "pnl-neg");
        }

        const posEl = document.getElementById("wallet-positions");
        if (posEl) {
            const positions = d.open_positions || [];
            if (positions.length === 0) {
                posEl.innerHTML = `<div class="wallet-no-pos">No open positions</div>`;
            } else {
                posEl.innerHTML = positions.map(p =>
                    `<div class="wallet-pos-row">
                        <span class="wallet-pos-sym copyable" data-copy-mint="${p.mint}" title="Copy contract address">${p.symbol || "?"} <span class="wallet-pos-entry-mc">${p.mc_at_buy ? ` @ ${formatUsd(p.mc_at_buy)}` : ""}</span></span>
                        <span class="wallet-pos-sol">${p.buy_sol} SOL</span>
                    </div>`
                ).join("");
            }
        }
    } catch (e) { console.warn("[WALLET] Fetch failed:", e); }
}

export function startWalletRefresh() {
    refreshWallet();
    setInterval(refreshWallet, WALLET_REFRESH_MS);
}

// ── Position Sync (backend → frontend badges) ───────────────────────────────
export async function syncBackendPositions() {
    try {
        const positions = await getPositions();
        if (!positions) return;

        for (const [mint, pos] of Object.entries(positions)) {
            let token = state.tokens.get(mint);
            if (!token) {
                token = {
                    symbol: pos.symbol, mc: pos.mc_at_buy || 0, ath: pos.mc_at_buy || 0,
                    type: "new", createdAt: Date.now(), lastPriceChangeTime: Date.now(),
                    previousMc: pos.mc_at_buy || 0, hasCrossed5k: true,
                    milestones: { crossed25k: pos.mc_at_buy ? Date.now() : null, crossed35k: null },
                    executedBuy: false, executedSell: false,
                };
                state.tokens.set(mint, token);
                // Import renderToken lazily to avoid circular dependency
                const { renderToken } = await import("./tokens.js");
                renderToken(mint);
            }
            if (!token.executedBuy && !pos.closing) {
                token.executedBuy   = true;
                token.buyConfirmed  = true;
                token.entryMc       = pos.mc_at_buy || 0;
                token.peakMcAfterBuy = pos.peak_mc  || pos.mc_at_buy || 0;
                token.stopMc        = pos.stop_mc   || 0;
                token.isBreakevenStop = false;
                const { updateRowExecStatus } = await import("./tokens.js");
                updateRowExecStatus(mint, "bought", token.entryMc);
            }
            if (token.buyConfirmed && !token.executedSell) {
                token.stopMc        = pos.stop_mc  || token.stopMc;
                token.peakMcAfterBuy = Math.max(token.peakMcAfterBuy || 0, pos.peak_mc || 0);
            }
        }

        // Detect positions closed by backend
        for (const [mint, token] of state.tokens) {
            if (token.buyConfirmed && !token.executedSell && !positions[mint]) {
                token.executedSell = true;
                const { updateRowExecStatus } = await import("./tokens.js");
                updateRowExecStatus(mint, "sold", token.entryMc);
                console.log(`[SYNC] Backend closed position for ${token.symbol}`);
            }
        }
    } catch { /* silent */ }
}

export function startPositionSync() {
    setInterval(syncBackendPositions, POSITION_SYNC_MS);
}

// ── Wallet position copy delegation ─────────────────────────────────────────
export function initWalletClipboard() {
    const walletPosEl = document.getElementById("wallet-positions");
    if (walletPosEl) {
        walletPosEl.addEventListener("click", function(e) {
            const target = e.target.closest("[data-copy-mint]");
            if (!target) return;
            e.stopPropagation();
            flashCopied(target);
            doCopy(target.dataset.copyMint);
        });
    }
}
