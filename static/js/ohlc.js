/**
 * ohlc.js — 1-minute OHLC built from live price updates.
 *
 * Every price tick is folded into its minute bucket and persisted, so a chart
 * can be replayed later without asking anything of the network. Bars are keyed
 * by token mint; each holds at most MAX_BARS minutes (12h) and the store keeps
 * the most recently updated MAX_MINTS tokens.
 */

const PREFIX = "pf_ohlc_";
const MAX_BARS = 720;
const MAX_MINTS = 60;

const store = new Map();        // mint -> bars (oldest first)
const saveTimers = new Map();
const listeners = new Set();
const dirty = new Map();        // mint -> latest bar, flushed once a second

// Coalesce notifications: charts repaint at 1 Hz, not on every tick.
setInterval(() => {
    if (!dirty.size) return;
    const batch = [...dirty.entries()];
    dirty.clear();
    for (const [mint, bar] of batch) {
        for (const fn of listeners) {
            try { fn(mint, bar); } catch { /* listener error */ }
        }
    }
}, 1000);

function storageKey(mint) {
    return PREFIX + mint;
}

function load(mint) {
    try {
        const raw = localStorage.getItem(storageKey(mint));
        if (!raw) return [];
        const parsed = JSON.parse(raw);
        if (!Array.isArray(parsed)) return [];
        // Bars written before the continuity rule existed are re-based here:
        // open = previous close, wicks widened to cover the body, gaps filled flat.
        return normalise(parsed);
    } catch {
        return [];
    }
}

/** Enforce the candle rules on an arbitrary bar list (ascending, 1-minute). */
function normalise(bars) {
    const sorted = bars
        .filter((b) => b && Number.isFinite(b.t) && Number.isFinite(b.c) && b.c > 0)
        .sort((a, b) => a.t - b.t);
    const out = [];
    for (const b of sorted) {
        const prev = out[out.length - 1];
        if (prev && b.t === prev.t) continue;
        if (prev) {
            for (let t = prev.t + 60; t < b.t; t += 60) {
                out.push({ t, o: prev.c, h: prev.c, l: prev.c, c: prev.c, v: 0 });
            }
        }
        const open = prev ? prev.c : (Number.isFinite(b.o) ? b.o : b.c);
        out.push({
            t: b.t,
            o: open,
            h: Math.max(Number(b.h) || 0, open, b.c),
            l: Math.min(Number(b.l) || Infinity, open, b.c),
            c: b.c,
            v: Number(b.v) || 0,
        });
    }
    return out;
}

function scheduleSave(mint, bars) {
    if (saveTimers.has(mint)) return;
    saveTimers.set(mint, setTimeout(() => {
        saveTimers.delete(mint);
        try {
            localStorage.setItem(storageKey(mint), JSON.stringify(bars));
            pruneMints();
        } catch { /* quota */ }
    }, 1500));
}

function pruneMints() {
    const keys = [];
    for (let i = 0; i < localStorage.length; i++) {
        const k = localStorage.key(i);
        if (k && k.startsWith(PREFIX)) keys.push(k);
    }
    if (keys.length <= MAX_MINTS) return;
    const withTime = keys.map(k => {
        try {
            const bars = JSON.parse(localStorage.getItem(k) || "[]");
            return { k, t: bars.length ? bars[bars.length - 1].t : 0 };
        } catch { return { k, t: 0 }; }
    }).sort((a, b) => a.t - b.t);
    for (const { k } of withTime.slice(0, keys.length - MAX_MINTS)) localStorage.removeItem(k);
}

/**
 * Fold one price observation into the current minute. Returns the bar.
 *
 * Candle rules (all timeframes):
 *   - body = open..close, wicks = high/low, high >= max(o,c), low <= min(o,c)
 *   - open > close => bearish, open < close => bullish
 *   - every candle opens at the previous candle's close; skipped buckets are
 *     filled with flat candles at that close, so the series never gaps
 */
export function record(mint, price, tsMs = Date.now()) {
    const value = Number(price);
    if (!mint || !isFinite(value) || value <= 0) return null;

    const minute = Math.floor(tsMs / 60000) * 60;   // epoch seconds
    let bars = store.get(mint);
    if (!bars) {
        bars = load(mint);
        store.set(mint, bars);
    }

    const last = bars[bars.length - 1];
    if (last && minute < last.t) return last;       // out-of-order tick: ignore

    let bar;
    if (last && last.t === minute) {
        last.h = Math.max(last.h, value);
        last.l = Math.min(last.l, value);
        last.c = value;
        bar = last;
    } else {
        // open at the previous close, filling any skipped buckets flat
        const open = last ? last.c : value;
        if (last) {
            for (let t = last.t + 60; t < minute; t += 60) {
                bars.push({ t, o: open, h: open, l: open, c: open, v: 0 });
            }
        }
        bar = {
            t: minute,
            o: open,
            h: Math.max(open, value),
            l: Math.min(open, value),
            c: value,
            v: 0,
        };
        bars.push(bar);
        if (bars.length > MAX_BARS) bars.splice(0, bars.length - MAX_BARS);
    }

    scheduleSave(mint, bars);
    dirty.set(mint, bar);
    return bar;
}

export function bars(mint) {
    let b = store.get(mint);
    if (!b) {
        b = load(mint);
        store.set(mint, b);
    }
    return b;
}

export function subscribe(fn) {
    listeners.add(fn);
    return () => listeners.delete(fn);
}

/** Seed from a create event's market cap so the first bar is not empty. */
export function seed(mint, price, tsMs = Date.now()) {
    if (bars(mint).length === 0) record(mint, price, tsMs);
}

/**
 * Fold bars into a coarser timeframe under the same candle rules:
 * body = open..close, wicks = high/low, and every candle opens at the previous
 * candle's close. Skipped buckets become flat candles instead of gaps.
 */
export function aggregate(bars, seconds) {
    if (!bars || !bars.length) return [];
    const span = Math.max(15, seconds || 15);
    const out = [];

    for (const b of bars) {
        const t = Math.floor(b.t / span) * span;
        const last = out[out.length - 1];

        if (!last) {
            out.push({
                t, o: b.o,
                h: Math.max(b.h, b.o, b.c),
                l: Math.min(b.l, b.o, b.c),
                c: b.c, v: b.v || 0,
            });
            continue;
        }
        if (t < last.t) continue;

        if (t === last.t) {
            last.h = Math.max(last.h, b.h, b.c);
            last.l = Math.min(last.l, b.l, b.c);
            last.c = b.c;
            last.v += b.v || 0;
            continue;
        }

        for (let fill = last.t + span; fill < t; fill += span) {
            out.push({ t: fill, o: last.c, h: last.c, l: last.c, c: last.c, v: 0 });
        }
        const open = last.c;
        out.push({
            t, o: open,
            h: Math.max(b.h, open, b.c),
            l: Math.min(b.l, open, b.c),
            c: b.c, v: b.v || 0,
        });
    }
    return out;
}
