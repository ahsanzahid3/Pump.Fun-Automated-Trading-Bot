/**
 * orders.js — draggable order levels on the chart (entry / stop loss / take profit).
 *
 * Three horizontal lines are drawn on the price series and can be dragged with
 * the mouse, cTrader-style: press near a line, move it to a price, release. The
 * levels are chart objects (price, not pixels), persisted per mint in
 * localStorage under `pf_orders_<mint>`, and mirrored on window.__orders.
 *
 * This module only *sets* levels. Nothing here submits an order.
 */

const COLORS = {
    entry: "#4f8cff",
    stop: "#f87171",
    target: "#4ade80",
};

const DEFAULTS = { entry: null, stop: null, target: null, amount: null };

const storageKey = (mint) => `pf_orders_${mint}`;

export function createOrderManager({ chart, series, container, onChange, onPlace, onCancel, toDisplay, fromDisplay }) {
    const show = (base) => (typeof toDisplay === "function" ? toDisplay(base) : base);
    const base = (display) => (typeof fromDisplay === "function" ? fromDisplay(display) : display);
    let mint = null;
    let levels = { ...DEFAULTS };
    let lines = {};
    let visible = false;
    let dragging = null;
    let armed = false;
    let pendingPlace = null;
    let visibleTitle = true;
    let cancelBtn = null;
    let placeTimer = null;

    function ensureCancelButton() {
        if (!cancelBtn) {
            cancelBtn = document.createElement("button");
            cancelBtn.id = "entry-cancel";
            cancelBtn.className = "entry-cancel";
            cancelBtn.type = "button";
            cancelBtn.title = "Cancel the buy stop, or close the running trade";
            cancelBtn.textContent = "\u00d7";
            cancelBtn.addEventListener("mousedown", (e) => e.stopPropagation());
            cancelBtn.addEventListener("click", (e) => {
                e.stopPropagation();
                if (typeof onCancel === "function") onCancel();
            });
            container.appendChild(cancelBtn);
        }
        return cancelBtn;
    }

    function positionCancelButton() {
        if (!cancelBtn) return;
        const level = levels.entry;
        const shown = visible && level !== null && level !== undefined;
        if (!shown) { cancelBtn.style.display = "none"; return; }
        const y = priceToY(show(level));
        if (y === null) { cancelBtn.style.display = "none"; return; }
        cancelBtn.style.display = "block";
        cancelBtn.style.top = `${Math.round(y - 8)}px`;
    }
    let emit = typeof onChange === "function" ? onChange : () => {};

    function priceToY(price) {
        const y = series.priceToCoordinate(price);
        return y === null || y === undefined ? null : y;
    }

    function drawOne(key, level, title, withLabel = true) {
        if (level === null || level === undefined || !isFinite(level)) return null;
        const price = show(level);
        if (!isFinite(price) || price <= 0) return null;
        return series.createPriceLine({
            price,
            color: COLORS[key],
            lineWidth: 1,
            lineStyle: LightweightCharts.LineStyle.Dashed,
            axisLabelVisible: withLabel,
            title,
        });
    }

    /** SL must sit below the entry and TP above it; the entry sits between them. */
    function enforce(moved) {
        const e = levels.entry;
        if (e === null || e === undefined) return;
        const sep = Math.max(Math.abs(e) * 0.0005, 1e-9);

        if (moved === "entry") {
            if (levels.stop !== null && levels.stop !== undefined) {
                levels.entry = Math.max(levels.entry, levels.stop + sep);
            }
            if (levels.target !== null && levels.target !== undefined) {
                levels.entry = Math.min(levels.entry, levels.target - sep);
            }
            return;
        }
        if (moved === "stop" && levels.stop !== null) {
            levels.stop = Math.min(levels.stop, e - sep);
        }
        if (moved === "target" && levels.target !== null) {
            levels.target = Math.max(levels.target, e + sep);
        }
    }

    function render(withLabels = true) {
        for (const key of Object.keys(lines)) {
            if (lines[key]) series.removePriceLine(lines[key]);
        }
        lines = {};
        positionCancelButton();
        if (!visible) return;
        const size = levels.amount ? ` ${levels.amount} SOL` : "";
        const entryTitle = levels.status === "open"
            ? `POSITION${size}`
            : levels.side === "limit" ? `BUY LIMIT${size}` : `BUY STOP${size}`;
        lines.entry = drawOne("entry", levels.entry, entryTitle, withLabels);
        lines.stop = drawOne("stop", levels.stop, "SL", withLabels);
        lines.target = drawOne("target", levels.target, "TP", withLabels);
    }

    function save() {
        if (!mint) return;
        try {
            localStorage.setItem(storageKey(mint), JSON.stringify(levels));
        } catch { /* storage full */ }
        window.__orders = { mint, ...levels };
        emit({ mint, ...levels });
    }

    function seed(displayPrice) {
        const b = base(displayPrice);
        if (!(b > 0)) return { ...DEFAULTS };
        return { entry: b, stop: b * 0.9, target: b * 1.25, amount: levels.amount || null };
    }

    function load(nextMint) {
        mint = nextMint;
        levels = { ...DEFAULTS };
        try {
            const raw = localStorage.getItem(storageKey(mint));
            if (raw) levels = { ...DEFAULTS, ...JSON.parse(raw) };
        } catch { /* ignore */ }

        // seed sensible levels from the last close when nothing is stored
        if (levels.entry === null) {
            const last = series.dataByIndex ? series.dataByIndex(1e9) : null;
            const price = last ? last.close : null;
            if (price) levels = seed(price);
        }
        save();
        render();
    }

    /** Which level is under this y (within a few pixels), if any. */
    function hit(y) {
        let best = null;
        let bestDist = 7;
        for (const key of ["entry", "stop", "target"]) {
            const level = levels[key];
            if (level === null || level === undefined) continue;
            const py = priceToY(show(level));
            if (py === null) continue;
            const d = Math.abs(py - y);
            if (d < bestDist) { bestDist = d; best = key; }
        }
        return best;
    }

    function localY(event) {
        const rect = container.getBoundingClientRect();
        return event.clientY - rect.top;
    }

    // capture phase so a drag does not turn into a chart pan
    function onDown(event) {
        if (event.target && event.target.closest && event.target.closest("#entry-cancel")) return;
        if (armed && event.button === 0) {
            // draw-and-drop: the click itself places the level
            const price = series.coordinateToPrice(localY(event));
            if (price && isFinite(price) && price > 0) {
                armed = false;
                container.style.cursor = "";
                const cb = pendingPlace || onPlace;
                pendingPlace = null;
                if (typeof cb === "function") cb(price);
            }
            event.preventDefault();
            event.stopPropagation();
            return;
        }
        if (!visible || event.button !== 0) return;
        const key = hit(localY(event));
        if (!key) return;
        dragging = key;
        event.preventDefault();
        event.stopPropagation();
        container.style.cursor = "ns-resize";
    }

    function onMove(event) {
        if (!visible) return;
        if (!dragging) {
            if (hit(localY(event))) container.style.cursor = "ns-resize";
            else if (container.style.cursor === "ns-resize") container.style.cursor = "";
            return;
        }
        const price = series.coordinateToPrice(localY(event));
        if (price === null || price === undefined || !isFinite(price) || price <= 0) return;
        const level = base(price);
        if (!(level > 0)) return;
        levels[dragging] = level;
        enforce(dragging);
        render(false);            // labels come back on release: no duplicates mid-drag
        event.preventDefault();
        event.stopPropagation();
    }

    function onUp() {
        if (!dragging) return;
        dragging = null;
        container.style.cursor = "";
        save();
        render(true);
    }

    ensureCancelButton();
    placeTimer = setInterval(positionCancelButton, 400);

    container.addEventListener("mousedown", onDown, true);
    window.addEventListener("mousemove", onMove, true);
    window.addEventListener("mouseup", onUp, true);

    return {
        setMint: load,
        arm(callback) {
            armed = true;
            visible = true;
            pendingPlace = typeof callback === "function" ? callback : null;
            container.style.cursor = "crosshair";
        },
        disarm() {
            armed = false;
            container.style.cursor = "";
        },
        get armed() { return armed; },
        /** Place an order from the ticket. All values are display units. */
        placeAt(order) {
            const o = typeof order === "object" && order !== null ? order : { entry: order };
            const entry = base(o.entry);
            if (!(entry > 0)) return false;
            const stop = o.stop != null ? base(o.stop) : entry * 0.9;
            const target = o.target != null ? base(o.target) : entry * 1.25;
            levels = {
                entry,
                stop: Math.min(stop, entry * 0.999),
                target: Math.max(target, entry * 1.001),
                amount: Number(o.amount) > 0 ? Number(o.amount) : null,
                side: o.side === "limit" ? "limit" : "stop",
                status: o.status === "open" ? "open" : "pending",
            };
            visible = true;
            visibleTitle = true;
            save();
            render();
            return true;
        },
        setAmount(amount) {
            levels.amount = Number(amount) > 0 ? Number(amount) : null;
            save();
            render();
        },
        toggle() {
            visible = !visible;
            render();
            return visible;
        },
        get visible() { return visible; },
        get levels() { return { mint, ...levels }; },
        setLevel(key, price) {
            if (!(key in levels)) return;
            levels[key] = base(Number(price));
            enforce(key);
            render();
            save();
        },
        clear() {
            levels = { ...DEFAULTS };
            render();
            save();
        },
        /** Re-project after a timeframe/scale change (lines are price-anchored). */
        refresh: render,
        /** Feed the latest price: pending -> position on a trade through the entry. */
        onPrice(displayPrice) {
            if (levels.status !== "pending" || levels.entry === null) return false;
            const spot = Number(displayPrice);
            if (!(spot > 0)) return false;
            const hit = levels.side === "limit"
                ? spot <= show(levels.entry)
                : spot >= show(levels.entry);
            if (!hit) return false;
            levels.status = "open";
            save();
            render();
            return true;
        },
        seed(displayPrice) {
            if (levels.entry !== null) return false;
            levels = seed(displayPrice);
            save();
            render();
            return true;
        },
        /** Levels in display units, for the footer readout. */
        view() {
            return { mint, entry: show(levels.entry), stop: show(levels.stop), target: show(levels.target),
                amount: levels.amount, side: levels.side, status: levels.status };
        },
        destroy() {
            if (placeTimer) clearInterval(placeTimer);
            cancelBtn?.remove();
            cancelBtn = null;
            container.removeEventListener("mousedown", onDown, true);
            window.removeEventListener("mousemove", onMove, true);
            window.removeEventListener("mouseup", onUp, true);
            for (const key of Object.keys(lines)) {
                if (lines[key]) series.removePriceLine(lines[key]);
            }
            lines = {};
        },
    };
}
