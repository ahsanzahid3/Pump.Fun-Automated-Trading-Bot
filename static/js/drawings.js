/* ── drawing tools (TradingView-style) ────────────────────────────────────────
   Objects are stored in CHART coordinates — UTC seconds + price — never in pixels, so they
   survive panning, zooming, timeframe changes and reloads. Rendering happens inside a
   lightweight-charts series primitive, which the library repaints on every frame; interaction
   is plain DOM events on the chart container, in the capture phase so a drag that is meant to
   draw never turns into a pan.

   Tools: trend line, ray, horizontal line, vertical line, rectangle (semi-transparent).
   Actions: colour, thickness, snap-to-candles, hide all, undo, delete, clear all.
   Persistence: localStorage key `klines.draw.<csv file>`, so every symbol/day keeps its own
   set of drawings.

   Adding a tool = one entry in DRAW_TOOLS + an icon + a branch in drawOne()/hitTest().
   ──────────────────────────────────────────────────────────────────────────── */

const DRAW_COLORS = ['#f5a623', '#26a69a', '#ef5350', '#e8e8ef', '#4f8cff', '#b06bf5'];
const DRAW_TOOLS = [
  { id: 'cursor', label: 'Cursor — select, move, delete' },
  { id: 'text', label: 'Text — click, type, Enter (double-click to edit)' },
  { id: 'note', label: 'Label — click a candle; the caption is laid out in a side column and joined to it by a leader' },
  { id: 'trend', label: 'Trend line — drag between two points' },
  { id: 'ray', label: 'Ray — drag; extends to the right edge' },
  { id: 'hline', label: 'Horizontal line — click a price level' },
  { id: 'vline', label: 'Vertical line — click a time' },
  { id: 'rect', label: 'Rectangle — drag a semi-transparent box' },
  { id: 'ruler', label: 'Ruler — drag to measure move %, bars, time and volume' },
];
const TEXT_PX = { 1: 11, 2: 14, 3: 18 };          // label size follows the thickness setting
const TEXT_FONT = px => `${px}px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace`;
const DRAW_ICONS = {
  cursor: '<path d="M5 2.5 L5 15.5 L8.2 12.2 L10.4 16.4 L12.3 15.4 L10.1 11.3 L14.5 11.3 Z" fill="currentColor" stroke="none"/>',
  text: '<path d="M4 4.5 h10 M9 4.5 V14"/><path d="M6.8 14 h4.4"/>',
  note: '<path d="M3.5 4.5 h7 l3 3 v7 h-10 z"/><path d="M10.5 4.5 v3 h3"/><path d="M5.5 11 h6"/>',
  trend: '<path d="M3.5 14.5 L14.5 3.5"/><circle cx="3.5" cy="14.5" r="1.5"/><circle cx="14.5" cy="3.5" r="1.5"/>',
  ray: '<path d="M3.5 14.5 L14.5 4.5"/><circle cx="3.5" cy="14.5" r="1.5"/><path d="M11.5 4.5 h3 v3"/>',
  hline: '<path d="M2 9 H16"/><circle cx="9" cy="9" r="1.6"/>',
  vline: '<path d="M9 2 V16"/><circle cx="9" cy="9" r="1.6"/>',
  rect: '<rect x="3" y="5" width="12" height="8" rx="1"/>',
  ruler: '<path d="M3 14 L14 3"/><path d="M3 11.5 v2.5 h2.5"/><path d="M11.5 3 h2.5 v2.5"/><path d="M6.5 10.5 l1 1 M8.5 8.5 l1 1 M10.5 6.5 l1 1"/>',
  magnet: '<path d="M5 3 v6 a4 4 0 0 0 8 0 V3"/><path d="M5 5.5 h3.5 M13 5.5 h-3.5"/>',
  eye: '<path d="M1.5 9 s3-4.5 7.5-4.5 S16.5 9 16.5 9 s-3 4.5-7.5 4.5 S1.5 9 1.5 9 Z"/><circle cx="9" cy="9" r="1.8"/>',
  trash: '<path d="M4 6 h10 M7.5 6 V4 h3 v2 M5.5 6 l.8 9 h5.4 l.8-9"/>',
  undo: '<path d="M4.5 8.5 h6 a3 3 0 1 1 0 6 H8"/><path d="M4.5 8.5 L7.5 5.5 M4.5 8.5 L7.5 11.5"/>',
  clear: '<circle cx="9" cy="9" r="6.2"/><path d="M6.6 6.6 l4.8 4.8 M11.4 6.6 l-4.8 4.8"/>',
};

function initDrawings(opts) {
  const chart = opts.chart;
  const series = opts.series;
  const container = opts.container;
  const getBars = opts.getBars || (() => []);
  const tzOffset = opts.getTzOffset || (() => 0);
  const fmt = opts.price || (v => String(v));

  const S = {
    tool: 'cursor', color: DRAW_COLORS[0], width: 1, magnet: true, hidden: false,
    objects: [], selected: null, draft: null, file: null, undo: [], drag: null,
  };
  let requestUpdate = () => { };

  /* ── coordinate helpers ─────────────────────────────────── */
  const ts = () => chart.timeScale();
  const bars = () => getBars();
  const tz = () => tzOffset();

  function idxAt(x) {                                   // bar index nearest a pixel column
    const l = ts().coordinateToLogical(x);
    const b = bars();
    if (l === null || !b.length) return -1;
    return Math.max(0, Math.min(b.length - 1, Math.round(l)));
  }
  function idxOfTime(t) {
    const b = bars();
    for (let i = 0; i < b.length; i++) if (b[i][0] === t) return i;
    return -1;
  }
  function pt(e) {                                      // pixel -> {x, y, t, p}
    const r = container.getBoundingClientRect();
    const x = e.clientX - r.left, y = e.clientY - r.top;
    const b = bars();
    const i = idxAt(x);
    let t = i >= 0 ? b[i][0] : null;
    let p = series.coordinateToPrice(y);
    if (S.magnet && i >= 0 && p !== null) {              // snap the price to the bar's OHLC
      let best = p, bd = 9;
      for (const v of [b[i][1], b[i][2], b[i][3], b[i][4]]) {
        const yy = series.priceToCoordinate(v);
        if (yy === null) continue;
        const d = Math.abs(yy - y);
        if (d < bd) { bd = d; best = v; }
      }
      p = best;
    }
    return { x, y, t, p };
  }
  const xOfP = p => series.priceToCoordinate(p);
  // A stored time may not sit on the current timeframe's grid (a 1m time viewed on 15m):
  // timeToCoordinate() returns null for those, which would make a vertical line vanish.
  // Fall back to the closest bar of the loaded set.
  function xOf(t) {
    const ts = chart.timeScale();
    let x = ts.timeToCoordinate(t + tz());
    if (x !== null) return x;
    const b = bars();
    if (!b.length) return null;
    let lo = 0, hi = b.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (b[mid][0] < t) lo = mid + 1; else hi = mid;
    }
    let best = b[lo][0];
    if (lo > 0 && Math.abs(b[lo - 1][0] - t) < Math.abs(best - t)) best = b[lo - 1][0];
    return ts.timeToCoordinate(best + tz());
  }
  const yOf = p => series.priceToCoordinate(p);

  /* ── object store ───────────────────────────────────────── */
  const hooks = { onChange: null };                    // the workspace subscribes for dirty tracking
  const key = () => 'klines.draw.' + (S.file || 'default');
  function save() {
    try { localStorage.setItem(key(), JSON.stringify({ v: 1, objects: S.objects })); } catch (e) { }
    if (hooks.onChange) { try { hooks.onChange(); } catch (e) { } }
  }
  function load() {
    S.objects = []; S.selected = null; S.undo = [];
    try {
      const raw = localStorage.getItem(key());
      if (raw) { const d = JSON.parse(raw); if (d && Array.isArray(d.objects)) S.objects = d.objects; }
    } catch (e) { }
    requestUpdate();
  }
  function setFile(f) { if (S.file !== f) { save(); S.file = f; load(); } }
  function pushUndo() {
    S.undo.push(JSON.stringify({ objects: S.objects, selected: S.selected }));
    if (S.undo.length > 80) S.undo.shift();
  }
  function undo() {
    const raw = S.undo.pop();
    if (!raw) return;
    const d = JSON.parse(raw);
    S.objects = d.objects; S.selected = d.selected;
    save(); requestUpdate();
  }
  function add(kind, t1, p1, t2, p2, color, width, text) {
    pushUndo();
    const o = { id: 'd' + Date.now().toString(36) + Math.random().toString(36).slice(2, 5),
                kind, times: [t1, t2], prices: [p1, p2],
                color: color || S.color, width: width || S.width };
    if (kind === 'text' || text != null) o.text = text || '';
    S.objects.push(o); S.selected = o.id;
    save(); requestUpdate();
    return o;
  }
  function removeObj(id) {
    pushUndo();
    S.objects = S.objects.filter(o => o.id !== id);
    if (S.selected === id) S.selected = null;
    save(); requestUpdate();
  }
  function clearAll() {
    if (!S.objects.length) return;
    pushUndo(); S.objects = []; S.selected = null;
    save(); requestUpdate();
  }

  /* ── hit testing (pixels) ───────────────────────────────── */
  function segDist(px, py, x1, y1, x2, y2) {
    const dx = x2 - x1, dy = y2 - y1;
    const L = dx * dx + dy * dy;
    let t = L ? ((px - x1) * dx + (py - y1) * dy) / L : 0;
    t = Math.max(0, Math.min(1, t));
    return Math.hypot(px - (x1 + t * dx), py - (y1 + t * dy));
  }
  function hitTest(p) {
    for (let i = S.objects.length - 1; i >= 0; i--) {
      const o = S.objects[i];
      if (o.kind === 'text') {                          // bounding box cached while drawing
        const bx = o._box;
        if (bx && p.x >= bx.x - 4 && p.x <= bx.x + bx.w + 4 &&
            p.y >= bx.y - 4 && p.y <= bx.y + bx.h + 4) return { o, part: 'move' };
        const tx = xOf(o.times[0]), ty = yOf(o.prices[0]);
        if (tx !== null && ty !== null && Math.hypot(p.x - tx, p.y - ty) <= 20) return { o, part: 'move' };
        continue;
      }
      if (o.kind === 'note') {
        const bx = o._box;
        if (bx && p.x >= bx.x - 4 && p.x <= bx.x + bx.w + 4 &&
            p.y >= bx.y - 4 && p.y <= bx.y + bx.h + 4) return { o, part: 'move' };
        const nx = xOf(o.times[0]), ny = yOf(o.prices[0]);
        if (nx !== null && ny !== null && Math.hypot(p.x - nx, p.y - ny) <= 12) return { o, part: 'move' };
        continue;
      }
      if (o.kind === 'hline') {
        const y = yOf(o.prices[0]);
        if (y !== null && Math.abs(p.y - y) <= 5) return { o, part: 'move' };
      } else if (o.kind === 'vline') {
        const x = xOf(o.times[0]);
        if (x !== null && Math.abs(p.x - x) <= 5) return { o, part: 'move' };
      } else {
        const x1 = xOf(o.times[0]), y1 = yOf(o.prices[0]);
        const x2 = xOf(o.times[1]), y2 = yOf(o.prices[1]);
        if (x1 === null || x2 === null || y1 === null || y2 === null) continue;
        if (Math.hypot(p.x - x1, p.y - y1) <= 7) return { o, part: 'p0' };
        if (Math.hypot(p.x - x2, p.y - y2) <= 7) return { o, part: 'p1' };
        if (o.kind === 'rect' || o.kind === 'ruler') {
          const L = Math.min(x1, x2), R = Math.max(x1, x2);
          const T = Math.min(y1, y2), B = Math.max(y1, y2);
          if (p.x >= L - 5 && p.x <= R + 5 && p.y >= T - 5 && p.y <= B + 5) return { o, part: 'move' };
          if (o.kind === 'ruler' && segDist(p.x, p.y, x1, y1, x2, y2) <= 5) return { o, part: 'move' };
        } else if (segDist(p.x, p.y, x1, y1, x2, y2) <= 5) return { o, part: 'move' };
      }
    }
    return null;
  }

  /* ── drag ───────────────────────────────────────────────── */
  function applyDrag(d, p) {
    const o = d.o, orig = d.orig;
    if (o.kind === 'hline') { o.prices[0] = p.p; return; }
    if (o.kind === 'vline') { o.times[0] = p.t; return; }
    if (d.part === 'p0') { o.times[0] = p.t; o.prices[0] = p.p; return; }
    if (d.part === 'p1') { o.times[1] = p.t; o.prices[1] = p.p; return; }
    const b = bars();
    const i0 = idxOfTime(orig.times[0]), i1 = idxOfTime(orig.times[1]);
    const j = idxAt(p.x), sj = idxAt(d.start.x);
    if (i0 < 0 || i1 < 0 || j < 0 || sj < 0) return;
    const dj = j - sj, dp = p.p - d.start.p;
    const at = i => b[Math.max(0, Math.min(b.length - 1, i))][0];
    o.times[0] = at(i0 + dj); o.times[1] = at(i1 + dj);
    o.prices[0] = orig.prices[0] + dp; o.prices[1] = orig.prices[1] + dp;
  }
  function setScroll(on) {
    chart.applyOptions({
      handleScroll: { mouseWheel: true, pressedMouseMove: on, horzTouchDrag: on, vertTouchDrag: false },
      handleScale: { axisPressedMouseMove: { time: on, price: false }, mouseWheel: true, pinch: on },
    });
  }

  /* ── labels ('note') ──────────────────────────────────────────────────────────────────────
     A note carries its own text and points at ONE candle (times[0]/prices[0]). Every note of the
     session is laid out in a side column before anything is painted: the boxes are de-collided
     top-to-bottom inside the pane, and each is joined to its candle by a two-segment leader
     (candle -> elbow at the label's row -> a short stub into the box), so dense labels stay
     readable instead of piling up on the candles. `side: 'left'|'right'` forces the column;
     otherwise the column is whichever half the candle sits in. */
  const NOTE_PX = 11, NOTE_PADX = 6, NOTE_PADY = 4, NOTE_GAP = 4, NOTE_MARGIN = 6, NOTE_ELBOW = 9;
  const noteFont = () => TEXT_FONT(NOTE_PX);
  function layoutNotes(c, list, W, H) {
    c.save();
    c.font = noteFont();
    const cols = { left: [], right: [] };
    for (const o of list) {
      if (o.kind !== 'note') continue;
      const ax = xOf(o.times[0]), ay = yOf(o.prices[0]);
      if (ax === null || ay === null) { o._lay = null; continue; }
      const tw = c.measureText(String(o.text || '')).width;
      const bw = tw + NOTE_PADX * 2, bh = NOTE_PX + NOTE_PADY * 2;
      const side = (o.side === 'left' || o.side === 'right') ? o.side : (ax < W / 2 ? 'left' : 'right');
      o._lay = { side, ax, ay, bw, bh, want: ay - bh / 2, by: ay - bh / 2,
                 bx: side === 'left' ? NOTE_MARGIN : W - bw - NOTE_MARGIN };
      cols[side].push(o);
    }
    for (const side of ['left', 'right']) {
      const arr = cols[side].sort((a, b) => a._lay.want - b._lay.want);
      const n = arr.length;
      if (!n) continue;
      const bh = arr[0]._lay.bh;
      let gap = NOTE_GAP;
      const room = H - 2 * NOTE_MARGIN;
      if (n * bh + (n - 1) * gap > room) gap = Math.max(0, (room - n * bh) / Math.max(1, n - 1));
      const total = n * bh + (n - 1) * gap;
      let y = Math.max(NOTE_MARGIN, Math.min(arr[0]._lay.want, H - NOTE_MARGIN - total));
      for (const o of arr) { o._lay.by = y; y += bh + gap; }
    }
    c.restore();
  }

  /* ── rendering ──────────────────────────────────────────── */
  function rgba(hex, a) {
    const n = parseInt(hex.slice(1), 16);
    return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`;
  }
  function hhmm(t) {
    const d = new Date(t * 1000), p = n => String(n).padStart(2, '0');
    return `${p(d.getUTCMonth() + 1)}-${p(d.getUTCDate())} ${p(d.getUTCHours())}:${p(d.getUTCMinutes())}`;
  }
  function drawOne(c, o, W, H, selected) {
    const w = o.width || 1;
    // ── glow: a halo behind the object so a highlighted line reads at a glance.
    // Set on EVERY call (0 when off), because the render loop saves and restores once for the whole
    // object list — a leftover shadowBlur would make every later line glow too.
    // box-shadow: 0 0 <glowBlur> <glowSpread> <glowColor> — the canvas equivalent is shadowBlur
    // plus a slightly wider stroke for the spread. Defaults match the operator's spec:
    //   0px 0px 20px 3px rgba(255,46,46,1)
    const glowOn = !!o.glow && o.kind !== 'text';
    const gBlur = o.glowBlur != null ? o.glowBlur : 20;
    const gSpread = glowOn ? (o.glowSpread != null ? o.glowSpread : 0) : 0;
    // canvas has no spread: a box-shadow of `0 0 B S` reaches roughly B + S past the edge, so the
    // spread widens the HALO (shadowBlur), never the line. The line keeps the width asked for.
    c.shadowBlur = glowOn ? (gBlur + gSpread) : 0;
    c.shadowColor = glowOn ? (o.glowColor || o.color) : 'rgba(0,0,0,0)';
    c.lineWidth = w;
    c.strokeStyle = o.color;
    c.setLineDash([]);
    const crisp = v => Math.round(v) + (w % 2 ? 0.5 : 0);      // 1px lines land on a pixel row
    if (o.kind === 'text') {
      const x = xOf(o.times[0]), y = yOf(o.prices[0]);
      if (x === null || y === null) return;
      const px = TEXT_PX[w] || TEXT_PX[1];
      c.save();
      c.font = TEXT_FONT(px);
      c.textAlign = 'left';
      c.textBaseline = 'middle';
      const tw = c.measureText(o.text || '').width;
      const padX = 5, h = px + 8;
      const bx = Math.round(x) + 3, by = Math.round(y - h / 2);
      c.fillStyle = 'rgba(8,8,10,0.74)';
      c.fillRect(bx, by, tw + padX * 2, h);
      c.strokeStyle = o.color;
      c.lineWidth = 1;
      c.strokeRect(bx + 0.5, by + 0.5, tw + padX * 2 - 1, h - 1);
      c.fillStyle = o.color;
      c.fillText(o.text || '', bx + padX, Math.round(y) + 0.5);
      c.restore();
      o._box = { x: bx, y: by, w: tw + padX * 2, h: h };   // cached for hit testing
      if (selected) {
        c.fillStyle = '#ffffff'; c.strokeStyle = o.color; c.lineWidth = 1.5;
        c.beginPath(); c.arc(Math.round(x), Math.round(y), 4, 0, 6.284); c.fill(); c.stroke();
      }
      return;
    }
    if (o.kind === 'note') {                            // an auto-placed label with a two-segment leader
      const L = o._lay;
      if (!L) return;
      // ONE straight ray, its length the candle-to-label distance (operator spec): no elbow and no
      // horizontal stub, so nothing on the pane reads as a horizontal line.
      const inner = L.side === 'left' ? L.bx + L.bw : L.bx;      // the box edge nearest the candle
      const row = Math.round(L.by + L.bh / 2) + 0.5;
      c.save();
      c.strokeStyle = o.color; c.lineWidth = 1; c.setLineDash([]);
      c.beginPath();
      c.moveTo(Math.round(L.ax) + 0.5, Math.round(L.ay) + 0.5);  // the candle it belongs to
      c.lineTo(inner + 0.5, row);                                // straight to the label box
      c.stroke();
      c.beginPath(); c.arc(Math.round(L.ax), Math.round(L.ay), 2.2, 0, 6.284);
      c.fillStyle = o.color; c.fill();
      c.font = noteFont(); c.textAlign = 'left'; c.textBaseline = 'middle';
      c.fillStyle = 'rgba(8,8,10,0.88)';
      c.fillRect(Math.round(L.bx), Math.round(L.by), L.bw, L.bh);
      c.strokeStyle = o.color; c.lineWidth = 1;
      c.strokeRect(Math.round(L.bx) + 0.5, Math.round(L.by) + 0.5, L.bw - 1, L.bh - 1);
      c.fillStyle = o.color;
      c.fillText(String(o.text || ''), Math.round(L.bx) + NOTE_PADX, Math.round(L.by + L.bh / 2) + 0.5);
      c.restore();
      o._box = { x: L.bx, y: L.by, w: L.bw, h: L.bh };           // cached for hit testing
      if (selected) {
        c.fillStyle = '#ffffff'; c.strokeStyle = o.color; c.lineWidth = 1.5;
        c.beginPath(); c.arc(Math.round(L.ax), Math.round(L.ay), 4, 0, 6.284); c.fill(); c.stroke();
      }
      return;
    }
    if (o.kind === 'ruler') {
      const rx1 = xOf(o.times[0]), ry1 = yOf(o.prices[0]);
      const rx2 = xOf(o.times[1]), ry2 = yOf(o.prices[1]);
      if (rx1 === null || rx2 === null || ry1 === null || ry2 === null) return;
      const up = o.prices[1] >= o.prices[0];
      const col = up ? UP : DOWN;
      const L = Math.min(rx1, rx2), R = Math.max(rx1, rx2);
      const T = Math.min(ry1, ry2), B = Math.max(ry1, ry2);
      c.fillStyle = rgba(col, 0.13);
      c.fillRect(L, T, R - L, B - T);
      c.strokeStyle = col;
      c.lineWidth = 1;
      c.strokeRect(L + 0.5, T + 0.5, R - L - 1, B - T - 1);
      c.beginPath(); c.moveTo(Math.round(rx1), Math.round(ry1)); c.lineTo(Math.round(rx2), Math.round(ry2)); c.stroke();
      c.fillStyle = col;
      for (const q of [[rx1, ry1], [rx2, ry2]]) { c.beginPath(); c.arc(q[0], q[1], 2.5, 0, 6.284); c.fill(); }
      const txt = rulerText(o);
      const tw = c.measureText(txt).width * 0.9;               // rough width guard for the clamp
      const lx = Math.max(2, Math.min(W - tw - 14, L));
      tag(c, lx, T - 11, txt, col, 'left');
      if (selected) {
        c.fillStyle = '#ffffff'; c.strokeStyle = o.color; c.lineWidth = 1.5;
        for (const q of [[rx1, ry1], [rx2, ry2]]) { c.beginPath(); c.arc(q[0], q[1], 4, 0, 6.284); c.fill(); c.stroke(); }
      }
      return;
    }
    if (o.kind === 'hline') {
      const y = yOf(o.prices[0]);
      if (y === null) return;
      const yy = crisp(y);
      c.beginPath(); c.moveTo(0, yy); c.lineTo(W, yy); c.stroke();
      tag(c, W - 4, yy, fmt(o.prices[0]), o.color, 'right');
    } else if (o.kind === 'vline') {
      const x = xOf(o.times[0]);
      if (x === null) return;
      const xx = crisp(x);
      c.beginPath(); c.moveTo(xx, 0); c.lineTo(xx, H); c.stroke();
      tag(c, xx, 4, hhmm(o.times[0] + tz()), o.color, 'top');
    } else {
      const x1 = xOf(o.times[0]), y1 = yOf(o.prices[0]);
      const x2 = xOf(o.times[1]), y2 = yOf(o.prices[1]);
      if (x1 === null || x2 === null || y1 === null || y2 === null) return;
      if (o.kind === 'rect') {
        const L = Math.round(Math.min(x1, x2)), T = Math.round(Math.min(y1, y2));
        const R = Math.round(Math.max(x1, x2)), B = Math.round(Math.max(y1, y2));
        c.fillStyle = rgba(o.color, 0.16);
        c.fillRect(L, T, R - L, B - T);
        c.strokeRect(L + 0.5, T + 0.5, R - L - 1, B - T - 1);
      } else {
        let ex = x2, ey = y2;
        if (o.kind === 'ray') {
          if (x2 !== x1) { const m = (y2 - y1) / (x2 - x1); const xe = x2 >= x1 ? W : 0; ex = xe; ey = y1 + m * (xe - x1); }
          else { ex = x1; ey = y2 >= y1 ? H : 0; }
        }
        c.beginPath(); c.moveTo(Math.round(x1), Math.round(y1)); c.lineTo(Math.round(ex), Math.round(ey)); c.stroke();
        if (o.kind === 'ray') { c.beginPath(); c.arc(x1, y1, 2.5, 0, 6.284); c.fillStyle = o.color; c.fill(); }
      }
    }
    if (selected) {
      const pts = o.kind === 'hline' ? [[W / 2, yOf(o.prices[0])]]
        : o.kind === 'vline' ? [[xOf(o.times[0]), H / 2]]
          : [[xOf(o.times[0]), yOf(o.prices[0])], [xOf(o.times[1]), yOf(o.prices[1])]];
      c.fillStyle = '#ffffff'; c.strokeStyle = o.color; c.lineWidth = 1.5;
      for (const [hx, hy] of pts) {
        if (hx === null || hy === null) continue;
        c.beginPath(); c.arc(hx, hy, 4, 0, 6.284); c.fill(); c.stroke();
      }
    }
  }
  /* the ruler's readout: move, %, bars, elapsed time and the volume traded over the span */
  function rulerText(o) {
    const bs = bars();                                   // getBars(), called per frame
    const meta = (opts.getMeta && opts.getMeta()) || {};
    const unit = String(meta.sym || '').replace(/USD.*$/, '');
    const p0 = o.prices[0], p1 = o.prices[1];
    const dp = p1 - p0;
    const pct = p0 ? (dp / p0) * 100 : 0;
    const sign = dp >= 0 ? '+' : '';
    const num = Math.abs(dp) >= 100 ? dp.toFixed(2) : Math.abs(dp) >= 1 ? dp.toFixed(3) : dp.toPrecision(4);
    const idxOf = t => { for (let i = 0; i < bs.length; i++) if (bs[i][0] === t + tz()) return i; return -1; };
    const i0 = idxOf(o.times[0]), i1 = idxOf(o.times[1]);
    let barsN = null, durSec = Math.abs(o.times[1] - o.times[0]), vol = null;
    if (i0 >= 0 && i1 >= 0) {
      const a = Math.min(i0, i1), b = Math.max(i0, i1);
      barsN = b - a;
      durSec = bs[b][0] - bs[a][0];
      vol = 0;
      for (let i = a; i <= b; i++) vol += bs[i][6];
    }
    const fmtDur = sec => {
      if (sec < 60) return sec + 's';
      const m = Math.round(sec / 60);
      if (m < 60) return m + 'm';
      const h = Math.floor(m / 60);
      if (h < 48) return h + 'h ' + (m % 60) + 'm';
      return Math.floor(h / 24) + 'd ' + (h % 24) + 'h';
    };
    const comp = v => Math.abs(v) >= 1e9 ? (v / 1e9).toFixed(2) + 'B'
      : Math.abs(v) >= 1e6 ? (v / 1e6).toFixed(2) + 'M'
        : Math.abs(v) >= 1e3 ? (v / 1e3).toFixed(2) + 'K' : v.toFixed(2);
    let out = sign + num + '  (' + sign + pct.toFixed(2) + '%)';
    if (barsN != null) out += '   ' + barsN + ' bars';
    out += '   ' + fmtDur(Math.round(durSec));
    if (vol != null) out += '   vol ' + comp(vol) + (unit ? ' ' + unit : '');
    return out;
  }

  function tag(c, x, y, text, color, align) {
    c.font = '10px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
    c.textBaseline = 'middle';
    const pad = 3, tw = c.measureText(text).width;
    let bx = align === 'right' ? x - tw - pad * 2 - 2 : align === 'left' ? x : x - tw / 2 - pad;
    let by = align === 'right' || align === 'left' ? y - 8 : y;
    c.fillStyle = color;
    c.fillRect(bx, by, tw + pad * 2, 15);
    c.fillStyle = '#0a0a0c';
    c.fillText(text, bx + pad, by + 8);
  }
  function render(target) {
    if (S.hidden) return;
    const list = S.draft ? S.objects.concat([S.draft]) : S.objects;
    if (!list.length) return;
    target.useMediaCoordinateSpace(scope => {
      const c = scope.context, W = scope.mediaSize.width, H = scope.mediaSize.height;
      c.save();
      c.beginPath(); c.rect(0, 0, W, H); c.clip();
      layoutNotes(c, list, W, H);
      for (const o of list) {
        try { drawOne(c, o, W, H, o.id === S.selected || o === S.draft); } catch (e) { }
      }
      c.restore();
    });
  }

  class DrawPrimitive {
    constructor() { this._v = [{ renderer: () => ({ draw: t => render(t) }) }]; }
    attached(p) { if (p && p.requestUpdate) requestUpdate = p.requestUpdate; }
    detached() { }
    updateAllViews() { }
    paneViews() { return this._v; }
  }
  series.attachPrimitive(new DrawPrimitive());

  /* ── text editor ────────────────────────────────────────── */
  let editing = null;
  function openEditor(o, px, py, isNew) {
    if (editing) return;
    const wrap = container.parentElement || container;
    const input = document.createElement('input');
    input.type = 'text';
    input.className = 'draw-input';
    input.value = o.text || '';
    input.placeholder = 'text…';
    input.spellcheck = false;
    input.style.left = Math.max(2, Math.round(px)) + 'px';
    input.style.top = Math.max(2, Math.round(py) - 11) + 'px';
    input.style.borderColor = o.color;
    input.style.color = o.color;
    wrap.appendChild(input);
    input.focus();
    input.select();
    editing = { o, input };
    let finished = false;
    function finish(commit) {
      if (finished) return;
      finished = true;
      const val = input.value.trim();
      try { input.remove(); } catch (e) { }
      editing = null;
      if (commit && val) {                            // Escape (or an empty value) changes nothing
        if (isNew) { pushUndo(); o.text = val; S.objects.push(o); S.selected = o.id; }
        else if (val !== o.text) { pushUndo(); o.text = val; }
        save();
      }
      S.draft = null;
      setTool('cursor');
      requestUpdate();
      hint();
    }
    input.addEventListener('keydown', e => {
      e.stopPropagation();
      if (e.key === 'Enter') finish(true);
      else if (e.key === 'Escape') finish(false);
    });
    input.addEventListener('blur', () => finish(true));
    return input;
  }
  function editExisting(o) {
    const px = xOf(o.times[0]), py = yOf(o.prices[0]);
    openEditor(o, px === null ? 40 : px, py === null ? 40 : py, false);
  }

  /* ── interaction ────────────────────────────────────────── */
  function inPane(e) {
    const r = container.getBoundingClientRect();
    const x = e.clientX - r.left, y = e.clientY - r.top;
    if (x < 0 || y < 0 || x > r.width || y > r.height) return null;
    return { x, y };
  }
  function onDown(e) {
    if (e.button !== 0) return;
    if (e.target && e.target.closest && e.target.closest('#draw-bar')) return;
    if (e.target && e.target.classList && e.target.classList.contains('draw-input')) return;
    if (editing) return;                              // the open editor's blur commits it
    const q = inPane(e);
    if (!q) return;
    const p = pt(e);
    if (S.tool === 'text') {                          // place a label and open the editor
      if (p.t === null || p.p === null) return;
      e.stopPropagation(); e.preventDefault();
      const o = { id: 'd' + Date.now().toString(36) + Math.random().toString(36).slice(2, 5),
                  kind: 'text', times: [p.t, p.t], prices: [p.p, p.p],
                  color: S.color, width: S.width, text: '' };
      openEditor(o, q.x, q.y, true);
      return;
    }
    if (S.tool === 'note') {                          // place a label; the layout picks its column
      if (p.t === null || p.p === null) return;
      e.stopPropagation(); e.preventDefault();
      const n = { id: 'd' + Date.now().toString(36) + Math.random().toString(36).slice(2, 5),
                  kind: 'note', times: [p.t, p.t], prices: [p.p, p.p],
                  color: S.color, width: S.width, text: '' };
      openEditor(n, q.x, q.y, true);
      return;
    }
    if (S.tool !== 'cursor') {                       // drawing a new object
      if (p.t === null || p.p === null) return;
      e.stopPropagation(); e.preventDefault();
      S.draft = { id: 'draft', kind: S.tool, times: [p.t, p.t], prices: [p.p, p.p],
                  color: S.color, width: S.width };
      S.drag = { o: S.draft, part: 'p1', start: p, orig: null, creating: true };
      setScroll(false);
      requestUpdate();
      return;
    }
    const h = hitTest(p);
    if (h) {                                          // grab an existing object
      e.stopPropagation(); e.preventDefault();
      pushUndo();
      S.selected = h.o.id;
      S.drag = { o: h.o, part: h.part, start: p, orig: JSON.parse(JSON.stringify(h.o)), creating: false };
      setScroll(false);
      requestUpdate();
    } else if (S.selected) {
      S.selected = null; requestUpdate();
    }
  }
  function onMove(e) {
    if (!S.drag) return;
    const p = pt(e);
    if (p.t === null || p.p === null) return;
    const d = S.drag;
    d.moved = Math.max(d.moved || 0, Math.hypot(p.x - d.start.x, p.y - d.start.y));
    if (d.creating) {
      const o = d.o;
      o.times[1] = p.t; o.prices[1] = p.p;
      if (o.kind === 'hline') { o.prices[0] = p.p; }
      if (o.kind === 'vline') { o.times[0] = p.t; }
    } else {
      applyDrag(d, p);
    }
    requestUpdate();
    e.preventDefault();
  }
  function onUp(e) {
    if (!S.drag) return;
    const d = S.drag;
    S.drag = null;
    setScroll(S.tool === 'cursor');
    if (d.creating) {
      const o = d.o;
      S.draft = null;
      const isTwoPoint = o.kind === 'rect' || o.kind === 'trend' || o.kind === 'ray';
      if (isTwoPoint && (d.moved || 0) < 4) {           // a stray click draws nothing
        S.selected = null;
      } else {
        add(o.kind, o.times[0], o.prices[0], o.times[1], o.prices[1]);
      }
      setTool('cursor');
    } else {
      save(); requestUpdate();
    }
  }
  function onKey(e) {
    if (e.target && (e.target.tagName === 'INPUT' || e.target.tagName === 'SELECT')) return;
    if (e.key === 'Escape') {
      if (S.draft) { S.draft = null; S.drag = null; setScroll(true); requestUpdate(); }
      else if (S.tool !== 'cursor') setTool('cursor');
      else if (S.selected) { S.selected = null; requestUpdate(); }
    } else if (e.key === 'Delete' || e.key === 'Backspace') {
      if (S.selected) { e.preventDefault(); removeObj(S.selected); }
    } else if (e.key === 'Enter') {                    // Enter edits the selected label
      const o = selectedObj();
      if (o && o.kind === 'text') { e.preventDefault(); editExisting(o); }
    } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z') {
      e.preventDefault(); undo();
    }
  }

  /* ── toolbar ────────────────────────────────────────────── */
  function setTool(id) {
    S.tool = id;
    S.draft = null;
    setScroll(id === 'cursor');
    bar.querySelectorAll('[data-tool]').forEach(b => b.classList.toggle('on', b.dataset.tool === id));
    hint();
    requestUpdate();
  }
  function selectedObj() { return S.objects.find(o => o.id === S.selected) || null; }
  function hint() {
    const t = DRAW_TOOLS.find(x => x.id === S.tool);
    const n = S.objects.length;
    hintEl.textContent = (t ? t.label : '') + (n ? `   ·   ${n} object${n > 1 ? 's' : ''}` : '')
      + (S.selected ? '   ·   Del removes it' : '');
  }
  const bar = document.getElementById('draw-bar');
  const hintEl = document.getElementById('draw-hint');
  function buildBar() {
    const svg = d => `<svg viewBox="0 0 18 18" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round">${d}</svg>`;
    let html = '';
    for (const t of DRAW_TOOLS) html += `<button data-tool="${t.id}" title="${t.label}">${svg(DRAW_ICONS[t.id])}</button>`;
    html += '<div class="sep"></div>';
    html += `<button data-act="magnet" class="on" title="Snap the price to candle OHLC">${svg(DRAW_ICONS.magnet)}</button>`;
    html += `<button data-act="hide" title="Hide / show all drawings">${svg(DRAW_ICONS.eye)}</button>`;
    html += `<button data-act="trash" title="Delete the selected object (Del)">${svg(DRAW_ICONS.trash)}</button>`;
    html += `<button data-act="undo" title="Undo (Ctrl+Z)">${svg(DRAW_ICONS.undo)}</button>`;
    html += `<button data-act="clear" title="Remove all drawings for this file">${svg(DRAW_ICONS.clear)}</button>`;
    html += '<div class="sep"></div>';
    html += '<div class="swatches">' + DRAW_COLORS.map((c, i) => `<div class="sw${i === 0 ? ' on' : ''}" data-color="${c}" style="background:${c}" title="Colour"></div>`).join('') + '</div>';
    html += '<div class="sep"></div>';
    html += [1, 2, 3].map(w => `<button data-width="${w}" class="${w === 1 ? 'on' : ''}" title="Line thickness">${svg(`<path d="M3 9 H15" stroke-width="${w * 1.4}"/>`)}</button>`).join('');
    bar.innerHTML = html;
    bar.addEventListener('click', e => {
      const b = e.target.closest('button, .sw');
      if (!b) return;
      e.stopPropagation();
      if (b.dataset.tool) { setTool(b.dataset.tool); return; }
      if (b.dataset.color) {
        S.color = b.dataset.color;
        bar.querySelectorAll('.sw').forEach(s => s.classList.toggle('on', s === b));
        const o = selectedObj(); if (o) { pushUndo(); o.color = S.color; save(); requestUpdate(); }
        return;
      }
      if (b.dataset.width) {
        S.width = +b.dataset.width;
        bar.querySelectorAll('[data-width]').forEach(s => s.classList.toggle('on', s === b));
        const o = selectedObj(); if (o) { pushUndo(); o.width = S.width; save(); requestUpdate(); }
        return;
      }
      switch (b.dataset.act) {
        case 'magnet':
          S.magnet = !S.magnet; b.classList.toggle('on', S.magnet); break;
        case 'hide':
          S.hidden = !S.hidden; b.classList.toggle('on', S.hidden); requestUpdate(); break;
        case 'trash':
          if (S.selected) removeObj(S.selected); break;
        case 'undo': undo(); break;
        case 'clear':
          if (S.objects.length && confirm(`Remove all ${S.objects.length} drawings for this file?`)) clearAll();
          break;
      }
      hint();
    });
    hint();
  }

  container.addEventListener('mousedown', onDown, true);      // capture: beat the chart's pan
  window.addEventListener('mousemove', onMove, true);
  window.addEventListener('mouseup', onUp, true);
  container.addEventListener('dblclick', e => {               // double-click a label to edit it
    if (editing) return;
    const p = pt(e);
    if (p.t === null) return;
    const h = hitTest(p);
    if (h && h.o.kind === 'text') {
      e.stopPropagation(); e.preventDefault();
      S.selected = h.o.id;
      requestUpdate();
      editExisting(h.o);
    }
  }, true);
  document.addEventListener('keydown', onKey);
  buildBar();

  const api = {
    S, setTool, setFile, add, removeObj, clearAll, undo, save, load,
    redraw: () => requestUpdate(),
    objects: () => S.objects,
    list: () => S.objects,
    snapshot: () => JSON.parse(JSON.stringify(S.objects)),
    restore: objs => {
      S.objects = Array.isArray(objs) ? JSON.parse(JSON.stringify(objs)) : [];
      S.selected = null; S.draft = null; S.drag = null;
      save(); requestUpdate();
    },
    hitTest, pt,
    measure: o => rulerText(o),
    tool: () => S.tool,
    editText: editExisting, isEditing: () => !!editing,
  };
  Object.defineProperty(api, 'onChange', {           // set by the workspace to track unsaved edits
    get: () => hooks.onChange,
    set: v => { hooks.onChange = v; },
  });
  window.__draw = api;
  return api;
}
