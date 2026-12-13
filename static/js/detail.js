/**
 * detail.js — token detail view with a full chart.
 *
 * Clicking a token reflows the dashboard: the list narrows to a left column and
 * this panel opens beside it with a chart (the same Lightweight Charts build the
 * renderer uses), the creation info, socials, launchpad and Dev Share.
 *
 * Chart features: 15s → 1D timeframes, candles + volume, OHLCV legend, market
 * cap / price and USD / SOL toggles, zoom / reset / fullscreen / PNG export, a
 * live price tag with a candle countdown, and wheel-over-axis price zoom.
 *
 * History comes from the bot's stored 15s candles; live prices arrive once a
 * second through ohlc.js, which folds every tick into its candle.
 */

import { state } from "./state.js";
import { bars as ohlcBars, subscribe as subscribeOhlc, aggregate } from "./ohlc.js";
import { createOrderManager } from "./orders.js";

const LW_SRC = "js/lw.js";
const DRAW_SRC = "js/drawings.js";
let drawLibPromise = null;
const TFS = [15, 30, 60, 300, 900, 3600, 14400, 86400];

let lwPromise = null;
let chart = null;
let candleSeries = null;
let volumeSeries = null;
let openMint = null;
let tfSeconds = 60;
let mode = "mcap";          // mcap | price
let currency = "usd";       // usd | sol
let baseBars = [];          // raw bars (15s or 1m), prices are USD market cap
let unsubscribe = null;
let countdownEl = null;
let priceTagEl = null;
let countdownTimer = null;
let drawings = null;
let orders = null;
let tzOffsetMin = -new Date().getTimezoneOffset();   // local zone by default
let marginTop = 0.12;
let marginBottom = 0.28;
const metaCache = new Map();
const paneState = new Map();     // mint -> { tfSeconds, mode, currency }
const openTabs = [];             // mints with an open chart, in tab order

function savePaneState() {
    if (!openMint) return;
    paneState.set(openMint, { tfSeconds, mode, currency });
}

function renderTabs() {
    const bar = document.getElementById("detail-tabs");
    if (!bar) return;
    bar.innerHTML = "";
    if (!openTabs.length) { bar.style.display = "none"; return; }
    bar.style.display = "flex";
    for (const mint of openTabs) {
        const token = state.tokens.get(mint);
        const chip = document.createElement("div");
        chip.className = "detail-tab" + (mint === openMint ? " active" : "");
        chip.dataset.mint = mint;
        chip.innerHTML = `<span>${(token?.symbol || mint.slice(0, 6)).replace(/[<>&]/g, "")}</span><button class="tab-close" title="Close chart">×</button>`;
        chip.addEventListener("click", (e) => {
            if (e.target.closest(".tab-close")) { closeTokenDetail(mint); return; }
            if (mint !== openMint) openTokenDetail(mint);
        });
        bar.appendChild(chip);
    }
}

const el = (id) => document.getElementById(id);

function esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (c) => (
        { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
    ));
}

function fmtUsd(n) {
    const v = Number(n);
    if (!isFinite(v) || v <= 0) return "—";
    if (v >= 1e6) return "$" + (v / 1e6).toFixed(2) + "M";
    if (v >= 1e3) return "$" + (v / 1e3).toFixed(2) + "k";
    return "$" + v.toFixed(2);
}

function loadChartLib() {
    if (window.LightweightCharts) return Promise.resolve();
    if (lwPromise) return lwPromise;
    lwPromise = new Promise((resolve, reject) => {
        const s = document.createElement("script");
        s.src = LW_SRC;
        s.onload = resolve;
        s.onerror = reject;
        document.head.appendChild(s);
    });
    return lwPromise;
}

function shorten(value, head = 8, tail = 6) {
    if (!value) return "—";
    return value.slice(0, head) + "…" + value.slice(-tail);
}

/* ── value transforms: bars are USD market cap ───────────────────────────── */

function tokenSupply(token) {
    const s = Number(token?.supply);
    return isFinite(s) && s > 0 ? s : 1e9;
}

/** Convert a USD market-cap value into what the axis should show. */
function displayValue(mcapUsd, token) {
    if (!isFinite(mcapUsd)) return 0;
    const sol = currency === "sol" ? mcapUsd / (window.__SOL_PRICE__ || 1) : mcapUsd;
    if (mode === "price") return sol / tokenSupply(token);
    return sol;
}

function baseValue(v) {
    const token = state.tokens.get(openMint);
    let value = Number(v) || 0;
    if (mode === "price") value *= tokenSupply(token);
    if (currency === "sol") value *= (window.__SOL_PRICE__ || 1);
    return value;
}

function fmtValue(v) {
    if (!isFinite(v)) return "—";
    const prefix = currency === "usd" ? "$" : "◎";
    if (mode === "price") {
        if (v === 0) return prefix + "0";
        // Small prices must stay readable: 0.00000426, not 4.26e-6
        const digits = v >= 1 ? 4 : Math.min(14, Math.ceil(-Math.log10(v)) + 3);
        const text = v.toFixed(digits).replace(/0+$/, "").replace(/\.$/, "");
        return prefix + text;
    }
    return prefix + (v >= 1e6 ? (v / 1e6).toFixed(2) + "M"
        : v >= 1e3 ? (v / 1e3).toFixed(2) + "k" : v.toFixed(2));
}

/* ── aggregation ─────────────────────────────────────────────────────────── */

/* ── metadata / info ─────────────────────────────────────────────────────── */

function socialLinks(meta) {
    const links = [];
    const add = (label, url) => {
        if (!url || typeof url !== "string") return;
        const href = /^https?:\/\//i.test(url) ? url : "https://" + url;
        links.push(`<a class="detail-link" href="${esc(href)}" target="_blank" rel="noopener">${label}</a>`);
    };
    add("Twitter", meta.twitter || meta.x);
    add("Telegram", meta.telegram);
    add("Website", meta.website);
    return links.join("") || `<span class="detail-muted">none in metadata</span>`;
}

function launchpad(meta, token) {
    const explicit = meta.createdOn || meta.created_on || meta.launchpad || meta.platform;
    if (explicit) return esc(explicit);
    return "pump.fun";
}

async function fetchMeta(uri) {
    if (!uri || !/^(https?|ipfs):\/\//i.test(uri)) return {};
    if (metaCache.has(uri)) return metaCache.get(uri);
    try {
        const res = await fetch("/api/meta?uri=" + encodeURIComponent(uri));
        if (!res.ok) return {};
        const meta = (await res.json()).meta || {};
        metaCache.set(uri, meta);
        return meta;
    } catch {
        return {};
    }
}

/** Stored 15s candles from the bot, extended with this browser's own bars. */
async function loadHistory(mint) {
    let history = [];
    try {
        const res = await fetch("/api/candles?mint=" + encodeURIComponent(mint) + "&tf=15");
        if (res.ok) history = (await res.json()).bars || [];
    } catch { /* offline */ }

    // Bars must be UTC seconds. Anything larger is a millisecond stamp — normalise
    // it here so a stale server build cannot wreck the time axis.
    const norm = (b) => {
        const t = Number(b.t) || 0;
        const sec = t > 1e11 ? Math.floor(t / 1000) : t;
        return { t: sec, o: b.o, h: b.h, l: b.l, c: b.c, v: b.v || 0 };
    };

    const byTime = new Map(history.map((b) => { const n = norm(b); return [n.t, n]; }));
    for (const b of ohlcBars(mint)) {
        const n = norm(b);
        byTime.set(n.t, n);
    }
    return [...byTime.values()].sort((a, b) => a.t - b.t);
}

function mergeBar(bar) {
    const last = baseBars[baseBars.length - 1];
    if (last && last.t === bar.t) {
        last.h = Math.max(last.h, bar.h);
        last.l = Math.min(last.l, bar.l);
        last.c = bar.c;
        last.v = bar.v || last.v || 0;
        return;
    }
    if (!last || bar.t > last.t) {
        baseBars.push({ t: bar.t, o: bar.o, h: bar.h, l: bar.l, c: bar.c, v: bar.v || 0 });
        if (baseBars.length > 8000) baseBars.splice(0, baseBars.length - 8000);
    }
}

/* ── chart ───────────────────────────────────────────────────────────────── */


/** Format a UTC timestamp in the selected zone (minutes east of UTC). */
function tzDate(seconds) {
    return new Date((seconds + tzOffsetMin * 60) * 1000);
}

function tickFormatter(time, tickMarkType) {
    const d = tzDate(time);
    const y = d.getUTCFullYear();
    const mon = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
        "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][d.getUTCMonth()];
    const day = String(d.getUTCDate()).padStart(2, "0");
    const hh = String(d.getUTCHours()).padStart(2, "0");
    const mm = String(d.getUTCMinutes()).padStart(2, "0");
    // 0 Year, 1 Month, 2 DayOfMonth, 3 Time, 4 TimeWithSeconds
    if (tickMarkType === 0) return String(y);
    if (tickMarkType === 1) return mon;
    if (tickMarkType === 2) return `${day} ${mon}`;
    if (tickMarkType === 4) return `${hh}:${mm}:${String(d.getUTCSeconds()).padStart(2, "0")}`;
    return `${hh}:${mm}`;
}

function tzLabel(minutes) {
    const sign = minutes < 0 ? "-" : "+";
    const abs = Math.abs(minutes);
    const h = Math.floor(abs / 60);
    const m = abs % 60;
    return `UTC${sign}${h}${m ? ":" + String(m).padStart(2, "0") : ""}`;
}

function fillTimezoneOptions() {
    const sel = el("detail-tz");
    if (!sel || sel.options.length) return;
    const saved = Number(localStorage.getItem("pf-tz-offset"));
    if (Number.isFinite(saved) && localStorage.getItem("pf-tz-offset") !== null) tzOffsetMin = saved;
    for (let m = -720; m <= 840; m += 60) {
        const o = document.createElement("option");
        o.value = String(m);
        o.textContent = tzLabel(m);
        if (m === tzOffsetMin) o.selected = true;
        sel.appendChild(o);
    }
    sel.addEventListener("change", () => {
        tzOffsetMin = Number(sel.value);
        try { localStorage.setItem("pf-tz-offset", String(tzOffsetMin)); } catch (e) { /* ignore */ }
        chart && chart.applyOptions({
            timeScale: { tickMarkFormatter: tickFormatter },
            localization: { timeFormatter: t => `${tickFormatter(t, 2)} ${tickFormatter(t, 3)} (${tzLabel(tzOffsetMin)})` },
        });
    });
}

/** Small readout of the order levels under the chart. */
function updateOrderFooter() {
    const box = el("detail-orders-info");
    if (!box) return;
    if (!orders || !orders.visible) { box.textContent = ""; return; }
    const levels = orders.view();
    const f = (v) => (v === null || v === undefined || !isFinite(v) ? "—" : fmtValue(Number(v)));
    const token = state.tokens.get(openMint);
    const drawn = aggregate(baseBars, tfSeconds);
    const lastBar = drawn[drawn.length - 1];
    const spot = lastBar && token ? displayValue(lastBar.c, token) : 0;
    const pct = (v) => {
        if (!spot || v === null || v === undefined || !isFinite(v)) return "";
        return ` (${(((v - spot) / spot) * 100).toFixed(1)}%)`;
    };
    const size = levels.amount ? `${levels.amount} SOL` : "—";
    box.innerHTML = `<span class="lvl entry">Entry ${f(levels.entry)}${pct(levels.entry)}</span>
        <span class="lvl stop">SL ${f(levels.stop)}${pct(levels.stop)}</span>
        <span class="lvl target">TP ${f(levels.target)}${pct(levels.target)}</span>
        <span class="lvl size">Size ${size}</span>`;
}

function closeOrderPrompt() {
    document.getElementById("order-ticket")?.remove();
}

function lastClose() {
    const drawn = aggregate(baseBars, tfSeconds);
    const lastBar = drawn[drawn.length - 1];
    const token = state.tokens.get(openMint);
    return lastBar && token ? displayValue(lastBar.c, token) : 0;
}

function fmtLevel(v) {
    if (!isFinite(v) || v <= 0) return "—";
    return mode === "price" ? String(+v.toFixed(10)) : String(Math.round(v * 100) / 100);
}

/**
 * cTrader-style order ticket: type, volume, entry, stop loss, take profit.
 * Entry/preview lines are draggable on the chart once placed.
 */
function openOrderTicket(defaultPrice) {
    const host = el("detail-chart");
    if (!host) return;
    closeOrderPrompt();

    const spot = Number(defaultPrice) || lastClose() || 0;
    let savedAmount = "0.05";
    try { savedAmount = localStorage.getItem("pf_order_amount") || savedAmount; } catch { /* ignore */ }

    const entry0 = spot || 0;
    const box = document.createElement("div");
    box.id = "order-ticket";
    box.className = "order-ticket";
    box.innerHTML = `
        <div class="ot-head">
            <span class="ot-side">BUY</span>
            <select id="ot-type" class="ot-type" title="Order type">
                <option value="stop">Stop</option>
                <option value="limit">Limit</option>
                <option value="market">Market</option>
            </select>
            <button id="ot-pick" class="ot-pick" title="Pick the entry on the chart">◎</button>
        </div>
        <div class="ot-price">Current <b>${fmtValue(spot)}</b></div>
        <label class="ot-row"><span>Volume (SOL)</span>
            <span class="ot-stepper">
                <button id="ot-minus" type="button">−</button>
                <input id="ot-amount" type="number" min="0.001" step="0.01" value="${esc(savedAmount)}">
                <button id="ot-plus" type="button">+</button>
            </span>
        </label>
        <label class="ot-row"><span>Entry</span><input id="ot-entry" type="number" step="0.01" value="${fmtLevel(entry0)}"></label>
        <label class="ot-row"><span>Stop loss</span><input id="ot-sl" type="number" step="0.01" value="${fmtLevel(entry0 * 0.9)}"><em id="ot-sl-pct">-10.0%</em></label>
        <label class="ot-row"><span>Take profit</span><input id="ot-tp" type="number" step="0.01" value="${fmtLevel(entry0 * 1.25)}"><em id="ot-tp-pct">+25.0%</em></label>
        <div class="ot-actions">
            <button id="ot-place" class="ot-place">Place</button>
            <button id="ot-cancel" class="ot-cancel">Cancel</button>
        </div>
        <button id="ot-buy" class="ot-buy">Buy now at market</button>
        <div class="ot-note" id="ot-note"></div>`;
    host.appendChild(box);

    const q = (id) => box.querySelector(id);
    const amountEl = q("#ot-amount");
    const entryEl = q("#ot-entry");
    const slEl = q("#ot-sl");
    const tpEl = q("#ot-tp");
    const typeEl = q("#ot-type");

    const refreshPct = () => {
        const e = Number(entryEl.value);
        const sl = Number(slEl.value);
        const tp = Number(tpEl.value);
        q("#ot-sl-pct").textContent = e && sl ? `${(((sl - e) / e) * 100).toFixed(1)}%` : "";
        q("#ot-tp-pct").textContent = e && tp ? `+${(((tp - e) / e) * 100).toFixed(1)}%` : "";
        // keep the sides honest while editing
        if (e && sl && sl >= e) q("#ot-sl-pct").classList.add("bad");
        else q("#ot-sl-pct").classList.remove("bad");
        if (e && tp && tp <= e) q("#ot-tp-pct").classList.add("bad");
        else q("#ot-tp-pct").classList.remove("bad");
    };

    // moving the entry keeps the protection offsets
    entryEl.addEventListener("input", () => {
        const e = Number(entryEl.value);
        if (!(e > 0)) return;
        slEl.value = fmtLevel(e * 0.9);
        tpEl.value = fmtLevel(e * 1.25);
        refreshPct();
    });
    [slEl, tpEl].forEach((i) => i.addEventListener("input", refreshPct));
    q("#ot-minus").addEventListener("click", () => {
        const v = Math.max(0.001, Number(amountEl.value) - 0.01);
        amountEl.value = String(Math.round(v * 1000) / 1000);
    });
    q("#ot-plus").addEventListener("click", () => {
        amountEl.value = String(Math.round((Number(amountEl.value) + 0.01) * 1000) / 1000);
    });
    q("#ot-pick").addEventListener("click", (e) => {
        e.stopPropagation();
        orders?.arm((price) => {
            entryEl.value = fmtLevel(price);
            entryEl.dispatchEvent(new Event("input"));
        });
        q("#ot-pick").classList.add("on");
    });

    const place = () => {
        const amount = Number(amountEl.value);
        const entry = Number(entryEl.value);
        const sl = Number(slEl.value);
        const tp = Number(tpEl.value);
        if (!(amount > 0) || !(entry > 0)) { amountEl.focus(); return; }
        if (!(sl > 0 && sl < entry)) { slEl.focus(); return; }
        if (!(tp > entry)) { tpEl.focus(); return; }
        try { localStorage.setItem("pf_order_amount", String(amount)); } catch { /* ignore */ }

        const type = typeEl.value;
        orders?.placeAt({
            entry,
            stop: sl,
            target: tp,
            amount,
            side: type === "limit" ? "limit" : "stop",
            status: type === "market" ? "open" : "pending",
        });
        orders?.disarm();
        el("detail-orders")?.classList.remove("on");
        updateOrderFooter();
        closeOrderPrompt();
    };

    const buyBtn = q("#ot-buy");
    const note = q("#ot-note");
    const modeNow = state.appMode || "monitor";
    if (modeNow === "monitor") {
        buyBtn.style.display = "none";
        note.textContent = "Monitor mode — orders are recorded, not sent.";
    } else {
        note.textContent = modeNow === "manual"
            ? "Manual mode — Buy now sends this order; Place only marks the level."
            : "Execute mode — the strategy may also enter on its own.";
        buyBtn.addEventListener("click", async (e) => {
            e.stopPropagation();
            const amount = Number(amountEl.value);
            const token = state.tokens.get(openMint);
            const symbol = token?.symbol || "";
            if (!confirm(`Market buy ${amount} SOL of ${symbol}?\n\nThis sends a real order from the bot wallet.`)) return;
            buyBtn.disabled = true;
            buyBtn.textContent = "Sending…";
            try {
                const { executeBuy } = await import("./api.js");
                const data = await executeBuy(openMint, symbol, token?.mc || 0);
                if (data && (data.ok || data.signature)) {
                    buyBtn.textContent = "Sent ✓";
                    console.log(`[MANUAL] buy sent for ${symbol}: ${data.signature || "ok"}`);
                } else {
                    buyBtn.textContent = "Failed";
                    console.warn("[MANUAL] buy rejected:", data);
                }
            } catch (err) {
                buyBtn.textContent = "Failed";
                console.error("[MANUAL] buy error", err);
            }
        });
    }

    q("#ot-place").addEventListener("click", (e) => { e.stopPropagation(); place(); });
    q("#ot-cancel").addEventListener("click", (e) => {
        e.stopPropagation();
        orders?.disarm();
        el("detail-orders")?.classList.remove("on");
        closeOrderPrompt();
    });
    box.addEventListener("keydown", (e) => {
        e.stopPropagation();
        if (e.key === "Enter") place();
        if (e.key === "Escape") { orders?.disarm(); closeOrderPrompt(); }
    });
    refreshPct();
    amountEl.focus();
    amountEl.select();
}

function buildChart(host) {
    if (!window.LightweightCharts || chart) return;
    chart = window.LightweightCharts.createChart(host, {
        layout: { background: { color: "transparent" }, textColor: "#cfcfcf", fontSize: 11 },
        grid: { vertLines: { color: "rgba(255,255,255,0.04)" }, horzLines: { color: "rgba(255,255,255,0.04)" } },
        rightPriceScale: {
            borderColor: "rgba(255,255,255,0.08)",
            scaleMargins: { top: marginTop, bottom: marginBottom },
            entireTextOnly: true,          // never clip a price label at the edge
            autoScale: true,
        },
        timeScale: {
            borderColor: "rgba(255,255,255,0.08)", timeVisible: true,
            secondsVisible: tfSeconds < 60, rightOffset: 6,
            tickMarkFormatter: tickFormatter,
            barSpacing: 9,               // a lone candle is not a hairline
        },
        localization: {
            timeFormatter: t => `${tickFormatter(t, 2)} ${tickFormatter(t, 3)} (${tzLabel(tzOffsetMin)})`,
        },
        crosshair: { mode: window.LightweightCharts.CrosshairMode.Normal },
    });
    candleSeries = chart.addCandlestickSeries({
        upColor: "#4ade80", downColor: "#f87171", borderVisible: false,
        wickUpColor: "#4ade80", wickDownColor: "#f87171",
        // A single flat bar would otherwise autoscale to a few cents of range.
        autoscaleInfoProvider: (original) => {
            const res = original();
            if (!res || !res.priceRange) return res;
            const { minValue, maxValue } = res.priceRange;
            const span = maxValue - minValue;
            const pad = span > 0
                ? Math.max(span * 0.12, Math.abs(maxValue) * 0.002)
                : Math.max(Math.abs(maxValue) * 0.01, 0.01);
            return { priceRange: { minValue: minValue - pad, maxValue: maxValue + pad }, margins: res.margins };
        },
    });
    // Volume lives on its own hidden scale: sharing the price scale made the
    // autoscaler union candle prices with volume and push the axis negative.
    window.__chartSeries = candleSeries;
    window.__chart = chart;
    volumeSeries = chart.addHistogramSeries({ priceFormat: { type: "volume" }, priceScaleId: "vol" });
    chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.8, bottom: 0 }, visible: false });

    // Our own tags replace the axis label so price and countdown sit flush.
    candleSeries.applyOptions({ lastValueVisible: false, priceLineVisible: true, priceLineStyle: 2 });
    volumeSeries.applyOptions({ lastValueVisible: false, priceLineVisible: false });

    priceTagEl = document.createElement("div");
    priceTagEl.className = "chart-price-tag";
    host.appendChild(priceTagEl);

    countdownEl = document.createElement("div");
    countdownEl.className = "chart-time-tag";
    countdownEl.textContent = "—";
    host.appendChild(countdownEl);

    // Wheel over the price axis zooms the price scale, elsewhere the time axis.
    host.addEventListener("wheel", (event) => {
        if (!chart || !candleSeries) return;
        const rect = host.getBoundingClientRect();
        const axisWidth = chart.priceScale("right").width();
        if ((event.clientX - rect.left) < host.clientWidth - axisWidth) return;
        event.preventDefault();
        event.stopPropagation();
        const step = Math.sign(event.deltaY) * 0.02;
        marginTop = Math.min(0.45, Math.max(0.02, marginTop + step));
        marginBottom = Math.min(0.45, Math.max(0.02, marginBottom + step));
        candleSeries.priceScale().applyOptions({ scaleMargins: { top: marginTop, bottom: marginBottom } });
        host.dataset.pmargin = marginTop.toFixed(3) + "," + marginBottom.toFixed(3);
        positionCountdown();
    }, { passive: false, capture: true });

    chart.subscribeCrosshairMove((param) => {
        const token = state.tokens.get(openMint);
        if (!token) return;
        const bar = param.seriesData ? param.seriesData.get(candleSeries) : null;
        if (!bar || param.time === undefined) { renderLegend(); return; }
        const vol = param.seriesData.get(volumeSeries);
        setLegend(
            displayValue(bar.open, token), displayValue(bar.high, token),
            displayValue(bar.low, token), displayValue(bar.close, token),
            vol ? vol.value : 0, null,
        );
    });

    const resize = () => chart && chart.applyOptions({ width: host.clientWidth, height: host.clientHeight });
    window.addEventListener("resize", resize);
    resize();
}

function setLegend(o, h, l, c, v, change) {
    const legend = el("detail-legend");
    if (!legend) return;
    const token = state.tokens.get(openMint);
    const name = token?.symbol || "";
    const unit = mode === "mcap" ? (currency === "usd" ? "MCap (USD)" : "MCap (SOL)")
        : (currency === "usd" ? "Price (USD)" : "Price (SOL)");
    const chg = change === null || change === undefined ? "" :
        `  <span class="${change >= 0 ? "up" : "down"}">${change >= 0 ? "+" : ""}${change.toFixed(2)}%</span>`;
    legend.innerHTML = `<span class="lg-name">${esc(name)} · ${unit}</span>
        <span class="lg-oh">O <b>${fmtValue(o)}</b></span>
        <span class="lg-oh">H <b>${fmtValue(h)}</b></span>
        <span class="lg-oh">L <b>${fmtValue(l)}</b></span>
        <span class="lg-oh">C <b>${fmtValue(c)}</b></span>
        <span class="lg-vol">Vol <b>${Number(v || 0).toFixed(2)}</b></span>${chg}`;
}

function renderLegend() {
    const token = state.tokens.get(openMint);
    if (!token) return;
    const bars = aggregate(baseBars, tfSeconds);
    const last = bars[bars.length - 1];
    if (!last) { setLegend(0, 0, 0, 0, 0, null); return; }
    const prev = bars[bars.length - 2];
    const change = prev && prev.c ? ((last.c - prev.c) / prev.c) * 100 : null;
    setLegend(
        displayValue(last.o, token), displayValue(last.h, token),
        displayValue(last.l, token), displayValue(last.c, token),
        last.v, change,
    );
}

function positionCountdown() {
    if (!chart || !candleSeries || !countdownEl || !priceTagEl) return;
    const host = el("detail-chart");
    const last = baseBars[baseBars.length - 1];
    if (!last) return;
    const token = state.tokens.get(openMint);
    const height = host ? host.clientHeight : 300;
    let y = candleSeries.priceToCoordinate(displayValue(last.c, token));
    if (y === null || y === undefined) y = height / 2;
    y = Math.max(16, Math.min(height - 30, y));

    const up = last.c >= last.o;
    const color = up ? "#4ade80" : "#f87171";

    priceTagEl.textContent = fmtValue(displayValue(last.c, token));
    priceTagEl.style.top = `${Math.round(y - 9)}px`;
    priceTagEl.style.background = color;
    priceTagEl.style.color = up ? "#04150b" : "#1b0505";

    countdownEl.style.top = `${Math.round(y + 9)}px`;
    countdownEl.style.color = color;
    countdownEl.style.borderColor = color;
}

function secondsToClose() {
    const now = Date.now() / 1000;
    return tfSeconds - (now % tfSeconds);
}

function formatCountdown(seconds) {
    const s = Math.max(0, Math.ceil(seconds));
    if (s >= 3600) {
        const h = Math.floor(s / 3600);
        const m = Math.floor((s % 3600) / 60);
        return `${h}h ${String(m).padStart(2, "0")}m`;
    }
    const m = Math.floor(s / 60);
    return `${m}:${String(s % 60).padStart(2, "0")}`;
}

function updateCountdown() {
    if (!countdownEl) return;
    const left = secondsToClose();
    countdownEl.textContent = formatCountdown(left);
    countdownEl.dataset.seconds = String(Math.ceil(left));
    countdownEl.classList.toggle("imminent", left <= 5);
    positionCountdown();
}

function renderSeries(fit) {
    if (!candleSeries) return;
    const token = state.tokens.get(openMint);
    const bars = aggregate(baseBars, tfSeconds);
    candleSeries.setData(bars.map((b) => ({
        time: b.t,
        open: displayValue(b.o, token), high: displayValue(b.h, token),
        low: displayValue(b.l, token), close: displayValue(b.c, token),
    })));
    volumeSeries.setData(bars.map((b) => ({
        time: b.t, value: b.v || 0,
        color: b.c >= b.o ? "rgba(74,222,128,0.35)" : "rgba(248,113,113,0.35)",
    })));
    if (fit) chart.timeScale().fitContent();
    {
        const lastBarForTrigger = bars[bars.length - 1];
        if (orders && lastBarForTrigger && token) {
            if (orders.onPrice(displayValue(lastBarForTrigger.c, token))) updateOrderFooter();
        }
    }

    const count = el("detail-bars");
    if (count) count.textContent = String(bars.length);
    renderLegend();
    updateCountdown();
}

function setTimeframe(seconds) {
    tfSeconds = seconds;
    document.querySelectorAll("#detail-tfs .tf-btn").forEach((btn) => {
        btn.classList.toggle("active", Number(btn.dataset.sec) === seconds);
    });
    chart && chart.applyOptions({ timeScale: { secondsVisible: seconds < 60 } });
    renderSeries(true);
    drawings?.redraw();
    orders?.refresh();
}

function setMode(next) {
    mode = next;
    el("detail-mode").textContent = mode === "mcap" ? "MCap" : "Price";
    renderSeries(false);
    drawings?.redraw();
    orders?.refresh();
}

function setCurrency(next) {
    currency = next;
    el("detail-currency").textContent = currency === "usd" ? "USD" : "SOL";
    renderSeries(false);
    drawings?.redraw();
    orders?.refresh();
}

/* ── info panel ──────────────────────────────────────────────────────────── */

function renderInfo(token, meta) {
    const box = el("detail-info");
    if (!box) return;

    const devPct = token.devPct === null || token.devPct === undefined ? "—" : token.devPct.toFixed(2) + "%";
    const devUsd = token.devUsd ? fmtUsd(token.devUsd) : "—";
    const bun = token.bundlerPct ? token.bundlerPct.toFixed(2) + "%" : "0%";

    box.innerHTML = `
        <div class="detail-grid">
            <div class="detail-field"><span>Name</span><b>${esc(token.name || token.symbol || "—")}</b></div>
            <div class="detail-field"><span>Symbol</span><b>${esc(token.symbol || "—")}</b></div>
            <div class="detail-field"><span>Price</span><b>${fmtUsd(token.mc)}</b></div>
            <div class="detail-field"><span>ATH</span><b>${fmtUsd(token.ath)}</b></div>
            <div class="detail-field"><span>Dev Share</span><b>${devPct} <em>${devUsd}</em></b></div>
            <div class="detail-field"><span>Bundlers</span><b>${bun}</b></div>
            <div class="detail-field"><span>Creator</span><b class="mono">${esc(shorten(token.creator))}</b></div>
            <div class="detail-field"><span>Launchpad</span><b>${launchpad(meta, token)}</b></div>
            <div class="detail-field wide"><span>Mint</span><b class="mono">${esc(token.mint || "—")}</b></div>
            <div class="detail-field wide"><span>Metadata</span><b class="mono">${token.uri ? `<a class="detail-link" href="${esc(token.uri)}" target="_blank" rel="noopener">${esc(token.uri.replace(/^(https?|ipfs):\/\//, "").slice(0, 64))}</a>` : "—"}</b></div>
            <div class="detail-field wide"><span>Socials</span><b>${socialLinks(meta)}</b></div>
        </div>`;
}

/* ── lifecycle ───────────────────────────────────────────────────────────── */



function loadDrawingLib() {
    if (typeof window.initDrawings === "function") return Promise.resolve(true);
    if (drawLibPromise) return drawLibPromise;
    drawLibPromise = new Promise((resolve) => {
        const s = document.createElement("script");
        s.src = DRAW_SRC;
        s.onload = () => resolve(typeof window.initDrawings === "function");
        s.onerror = () => resolve(false);
        document.head.appendChild(s);
    });
    return drawLibPromise;
}

/** Attach the renderer's drawing engine to this chart (trend lines, fib, text, ruler…). */
function initDrawingEngine(mint) {
    if (!drawings && typeof window.initDrawings === "function") {
        drawings = window.initDrawings({
            chart,
            series: candleSeries,
            container: el("detail-chart"),
            getBars: () => {
                const token = state.tokens.get(openMint);
                return aggregate(baseBars, tfSeconds).map((b) => [
                    b.t,
                    displayValue(b.o, token), displayValue(b.h, token),
                    displayValue(b.l, token), displayValue(b.c, token),
                ]);
            },
            getTzOffset: () => 0,
            price: (v) => fmtValue(v),
            getMeta: () => ({
                symbol: state.tokens.get(openMint)?.symbol || "",
                file: openMint,
            }),
        });
    }
    if (drawings) drawings.setFile(mint);
}

export async function openTokenDetail(mint) {
    const token = state.tokens.get(mint);
    if (!token) {
        const i = openTabs.indexOf(mint);
        if (i >= 0) openTabs.splice(i, 1);
        renderTabs();
        if (!openTabs.length) hideDetailPanel();
        return;
    }

    if (!openTabs.includes(mint)) openTabs.push(mint);
    savePaneState();
    const saved = paneState.get(mint);
    if (saved) {
        tfSeconds = saved.tfSeconds;
        mode = saved.mode;
        currency = saved.currency;
        document.querySelectorAll("#detail-tfs .tf-btn").forEach((btn) => {
            btn.classList.toggle("active", Number(btn.dataset.sec) === tfSeconds);
        });
        const modeBtn = el("detail-mode");
        if (modeBtn) modeBtn.textContent = mode === "mcap" ? "MCap" : "Price";
        const curBtn = el("detail-currency");
        if (curBtn) curBtn.textContent = currency === "usd" ? "USD" : "SOL";
    }

    openMint = mint;
    renderTabs();
    document.querySelector(".layout")?.classList.add("detail-open");
    document.dispatchEvent(new CustomEvent("pfl:layout", { detail: { open: true } }));
    const panel = el("token-detail");
    if (panel) panel.hidden = false;

    el("detail-symbol").textContent = token.symbol || "—";
    el("detail-mint").textContent = mint;
    el("detail-mint").title = mint;
    renderInfo(token, {});

    try {
        await loadChartLib();
    } catch {
        return;
    }
    if (openMint !== mint) return;

    const host = el("detail-chart");
    fillTimezoneOptions();
    buildChart(host);
    baseBars = await loadHistory(mint);
    loadDrawingLib().then(() => { if (openMint) initDrawingEngine(mint); });

    if (!orders && candleSeries) {
        orders = createOrderManager({
            chart,
            series: candleSeries,
            container: host,
            toDisplay: (level) => displayValue(level, state.tokens.get(openMint)),
            fromDisplay: (display) => baseValue(display),
            onChange: (levels) => { if (levels.mint === openMint) updateOrderFooter(levels.mint); },
            onPlace: (price) => {
                el("detail-orders")?.classList.remove("on");
                openOrderTicket(price);
            },
            onCancel: () => {
                const token = state.tokens.get(openMint);
                const running = Boolean(token && token.buyConfirmed && !token.executedSell);
                if (running) {
                    // a live position: hand off to the existing close path (it confirms)
                    window.handleManualSell?.(openMint);
                    return;
                }
                orders?.clear();          // pending buy stop: just stand down
                updateOrderFooter();
            },
        });
        window.__ordersMgr = orders;
    }
    if (orders) { orders.setMint(mint); updateOrderFooter(); }
    if (openMint !== mint) return;
    renderSeries(true);
    {
        // seed from the last drawn candle, so tokens without a live price still get levels
        const token = state.tokens.get(mint);
        const drawn = aggregate(baseBars, tfSeconds);
        const lastBar = drawn[drawn.length - 1];
        if (orders && lastBar && token) orders.seed(displayValue(lastBar.c, token));
        updateOrderFooter();
    }

    if (countdownTimer) clearInterval(countdownTimer);
    countdownTimer = setInterval(() => {
        if (openMint === mint) updateCountdown();
    }, 250);

    fetchMeta(token.uri).then((meta) => {
        if (openMint === mint) renderInfo(token, meta);
    });

    if (unsubscribe) unsubscribe();
    unsubscribe = subscribeOhlc((changedMint, bar) => {
        if (changedMint !== openMint) return;
        mergeBar(bar);
        // Always repaint from the aggregated series: the continuity rule (open =
        // previous close) only exists there, so an incremental candleSeries.update
        // with the raw live bar could draw a body detached from the last close.
        renderSeries(false);
    });
}

export function closeTokenDetail(mint) {
    const target = mint || openMint;
    const idx = openTabs.indexOf(target);
    if (idx >= 0) openTabs.splice(idx, 1);
    if (target) paneState.delete(target);

    // A tab whose token has been pruned cannot be re-opened: drop it.
    for (let i = openTabs.length - 1; i >= 0; i--) {
        if (!state.tokens.has(openTabs[i])) openTabs.splice(i, 1);
    }

    const closingVisible = mint === undefined || mint === openMint;
    if (openTabs.length && closingVisible) {
        const next = openTabs[openTabs.length - 1];
        openTokenDetail(next);
        return;
    }
    if (openTabs.length) { renderTabs(); return; }
    hideDetailPanel();
}

function hideDetailPanel() {
    openMint = null;
    renderTabs();
    document.querySelector(".layout")?.classList.remove("detail-open");
    document.dispatchEvent(new CustomEvent("pfl:layout", { detail: { open: false } }));
    const panel = el("token-detail");
    if (panel) panel.hidden = true;
    if (unsubscribe) { unsubscribe(); unsubscribe = null; }
    if (countdownTimer) { clearInterval(countdownTimer); countdownTimer = null; }
}

export function initDetail() {
    el("detail-close")?.addEventListener("click", () => closeTokenDetail());

    document.addEventListener("keydown", (e) => {
        if (e.key === "Escape") closeTokenDetail();
    });

    document.querySelectorAll("#detail-tfs .tf-btn").forEach((btn) => {
        btn.addEventListener("click", (e) => {
            e.stopPropagation();
            setTimeframe(Number(btn.dataset.sec));
        });
    });

    // Click opens the ticket at the market; dragging the button drops a level
    // wherever it is released, which becomes the trigger price.
    el("detail-orders")?.addEventListener("mousedown", (event) => {
        if (!orders || event.button !== 0) return;
        const btn = event.currentTarget;
        const host = el("detail-chart");
        if (!host || !candleSeries) return;

        event.preventDefault();
        const startX = event.clientX;
        const startY = event.clientY;
        let moved = false;
        let price = 0;

        const guide = document.createElement("div");
        guide.className = "drop-guide";
        const tag = document.createElement("span");
        tag.className = "drop-guide-label";
        guide.appendChild(tag);

        const onMove = (ev) => {
            if (!moved && Math.hypot(ev.clientX - startX, ev.clientY - startY) < 5) return;
            if (!moved) {
                moved = true;
                document.body.classList.add("dragging-order");
                host.appendChild(guide);
            }
            const rect = host.getBoundingClientRect();
            const y = Math.max(0, Math.min(rect.height, ev.clientY - rect.top));
            const p = candleSeries.coordinateToPrice(y);
            if (p === null || !isFinite(p) || p <= 0) return;
            price = p;
            const above = p >= (lastClose() || 0);
            tag.textContent = `${above ? "BUY STOP" : "BUY LIMIT"} ${fmtValue(p)}`;
            tag.classList.toggle("below", !above);
            guide.style.top = `${Math.round(y)}px`;
            guide.style.display = "block";
        };

        const onUp = () => {
            window.removeEventListener("mousemove", onMove, true);
            window.removeEventListener("mouseup", onUp, true);
            document.body.classList.remove("dragging-order");
            guide.remove();

            if (!moved) {
                if (document.getElementById("order-ticket")) closeOrderPrompt();
                else { openOrderTicket(lastClose()); btn.classList.add("on"); }
                return;
            }
            const rect = host.getBoundingClientRect();
            if (price > 0) {
                const inside = true; // the guide only tracks while over the chart
                if (inside) {
                    openOrderTicket(price);
                    btn.classList.add("on");
                }
            }
        };

        window.addEventListener("mousemove", onMove, true);
        window.addEventListener("mouseup", onUp, true);
    });

    el("detail-mode")?.addEventListener("click", () => setMode(mode === "mcap" ? "price" : "mcap"));
    el("detail-currency")?.addEventListener("click", () => setCurrency(currency === "usd" ? "sol" : "usd"));
    el("detail-zoom-in")?.addEventListener("click", () => chart?.timeScale().zoomIn());
    el("detail-zoom-out")?.addEventListener("click", () => chart?.timeScale().zoomOut());
    el("detail-reset")?.addEventListener("click", () => chart?.timeScale().fitContent());

    el("detail-fullscreen")?.addEventListener("click", () => {
        const host = el("detail-chart");
        if (!host) return;
        if (document.fullscreenElement) document.exitFullscreen();
        else host.requestFullscreen?.().catch(() => {});
    });

    el("detail-shot")?.addEventListener("click", async () => {
        if (!chart) return;
        try {
            const canvas = await chart.takeScreenshot();
            const link = document.createElement("a");
            link.download = `${state.tokens.get(openMint)?.symbol || "chart"}.png`;
            link.href = canvas.toDataURL("image/png");
            link.click();
        } catch { /* screenshot unsupported */ }
    });

    // Delegated clicks: ignore only real controls (action buttons, links, copy).
    document.addEventListener("click", (e) => {
        if (e.target.closest(".col-action, button, a, .copy-btn")) return;
        const row = e.target.closest(".token-row[data-mint]");
        if (!row) return;
        const mint = row.getAttribute("data-mint");
        if (mint) openTokenDetail(mint);
    });
}
