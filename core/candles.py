#!/usr/bin/env python3
"""
core/candles.py — 15-second OHLC candles and fill markers, one file per token.

The renderer reads these files directly:

    <CANDLES_DIR>/<mint>.csv          closed bars: t,o,h,l,c,v   (t = epoch ms)
    <CANDLES_DIR>/<mint>.live.json    the still-forming bar, rewritten once a second
    <CANDLES_DIR>/<mint>.trades.jsonl one JSON object per fill: t, side, price, sol, sig

Prices are the same numbers the dashboard uses (USD market cap when a SOL price
is known, otherwise SOL market cap), so a chart and the UI never disagree.
"""

from __future__ import annotations

import json
import os
import threading
import time

HEADER = "t,o,h,l,c,v,dev_pct,block0_pct\n"


class CandleStore:
    def __init__(self, root: str, seconds: int = 15, flush_interval: float = 1.0):
        self.root = root
        self.seconds = max(1, int(seconds))
        self.flush_interval = flush_interval
        self._lock = threading.Lock()
        self._forming: dict[str, dict] = {}
        self._meta: dict[str, dict] = {}
        self._stop = threading.Event()
        os.makedirs(self.root, exist_ok=True)
        self._flusher = threading.Thread(target=self._flush_loop, daemon=True)
        self._flusher.start()

    # ── per-token creation stats ─────────────────────────────────────────────
    def set_meta(self, mint: str, dev_pct: float | None = None,
                 block0_pct: float | None = None) -> None:
        """Record how much of supply the dev and block 0 took (percent of 1e9)."""
        if not mint:
            return
        with self._lock:
            entry = self._meta.setdefault(mint, {})
            if dev_pct is not None:
                entry["dev_pct"] = round(float(dev_pct), 6)
            if block0_pct is not None:
                entry["block0_pct"] = round(float(block0_pct), 6)

    def meta(self, mint: str) -> dict:
        with self._lock:
            return dict(self._meta.get(mint) or {})

    # ── paths ────────────────────────────────────────────────────────────────
    def csv_path(self, mint: str) -> str:
        return os.path.join(self.root, f"{mint}.csv")

    def live_path(self, mint: str) -> str:
        return os.path.join(self.root, f"{mint}.live.json")

    def markers_path(self, mint: str) -> str:
        return os.path.join(self.root, f"{mint}.trades.jsonl")

    # ── ingest ───────────────────────────────────────────────────────────────
    def _last_closed(self, mint: str):
        """(close, bucket_start_seconds) of the newest bar already on disk."""
        path = self.csv_path(mint)
        if not os.path.exists(path):
            return None
        try:
            with open(path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                fh.seek(max(0, size - 4096))
                lines = fh.read().decode("utf-8", "replace").strip().splitlines()
        except OSError:
            return None
        for line in reversed(lines):
            parts = line.split(",")
            if len(parts) >= 6 and parts[0].strip().isdigit():
                try:
                    return float(parts[4]), int(parts[0]) // 1000
                except ValueError:
                    continue
        return None

    def add_trade(self, mint: str, price: float, sol: float = 0.0, ts: float | None = None) -> None:
        """Fold one trade into its 15-second bucket.

        Candle rules: the body is open..close, wicks are high/low, and a candle
        opens at the previous candle's close. Buckets with no trades become flat
        candles at that close, so the stored series never gaps.
        """
        if not mint or price is None:
            return
        try:
            price = float(price)
        except (TypeError, ValueError):
            return
        if price <= 0:
            return

        ts = ts if ts is not None else time.time()
        bucket = int(ts // self.seconds) * self.seconds
        with self._lock:
            bar = self._forming.get(mint)
            if bar is None or bar["t"] != bucket:
                if bar is not None:
                    self._append_bar(mint, bar)
                    prev_close, prev_t = bar["c"], bar["t"]
                else:
                    last = self._last_closed(mint)
                    if last is not None:
                        prev_close, prev_t = last
                    else:
                        prev_close, prev_t = price, None

                # fill any skipped buckets flat so continuity holds everywhere
                if prev_t is not None:
                    fill = prev_t + self.seconds
                    while fill < bucket:
                        self._append_bar(mint, {"t": fill, "o": prev_close, "h": prev_close,
                                                "l": prev_close, "c": prev_close, "v": 0.0})
                        fill += self.seconds

                open_price = prev_close
                self._forming[mint] = {
                    "t": bucket,
                    "o": open_price,
                    "h": max(open_price, price),
                    "l": min(open_price, price),
                    "c": price,
                    "v": float(sol or 0.0),
                }
            else:
                bar["h"] = max(bar["h"], price, bar["o"])
                bar["l"] = min(bar["l"], price, bar["o"])
                bar["c"] = price
                bar["v"] += float(sol or 0.0)

    def mark_trade(self, mint: str, side: str, price: float, sol: float = 0.0,
                   signature: str = "", ts: float | None = None) -> None:
        """Record a fill so the chart can draw the entry/exit."""
        if not mint:
            return
        record = {
            "t": int(ts if ts is not None else time.time()),
            "side": side,
            "price": float(price or 0.0),
            "sol": float(sol or 0.0),
            "sig": signature or "",
        }
        with self._lock:
            with open(self.markers_path(mint), "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record) + "\n")

    # ── persistence ──────────────────────────────────────────────────────────
    def _append_bar(self, mint: str, bar: dict) -> None:
        path = self.csv_path(mint)
        new_file = not os.path.exists(path)
        meta = self._meta.get(mint) or {}
        dev = meta.get("dev_pct")
        block0 = meta.get("block0_pct")
        dev_txt = "" if dev is None else dev
        block0_txt = "" if block0 is None else block0
        with open(path, "a", encoding="utf-8") as fh:
            if new_file:
                fh.write(HEADER)
            fh.write("{t},{o},{h},{l},{c},{v},{dev},{b0}\n".format(
                t=int(bar["t"] * 1000),
                o=round(bar["o"], 8), h=round(bar["h"], 8),
                l=round(bar["l"], 8), c=round(bar["c"], 8),
                v=round(bar["v"], 9),
                dev=dev_txt, b0=block0_txt,
            ))

    def _flush_loop(self) -> None:
        while not self._stop.wait(self.flush_interval):
            try:
                self.flush_forming()
            except Exception:
                pass

    def flush_forming(self) -> None:
        """Publish the open bar so a chart can render it live."""
        with self._lock:
            for mint, bar in self._forming.items():
                try:
                    meta = self._meta.get(mint) or {}
                    with open(self.live_path(mint), "w", encoding="utf-8") as fh:
                        json.dump({"t": int(bar["t"] * 1000), "o": bar["o"], "h": bar["h"],
                                   "l": bar["l"], "c": bar["c"], "v": bar["v"],
                                   "dev_pct": meta.get("dev_pct"),
                                   "block0_pct": meta.get("block0_pct")}, fh)
                except OSError:
                    pass

    def stop(self) -> None:
        self._stop.set()


def _build() -> CandleStore:
    try:
        from config import CANDLES_DIR, CANDLE_SECONDS
    except Exception:  # pragma: no cover - config always present in the app
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        return CandleStore(os.path.join(base, "data", "candles"), 15)
    return CandleStore(CANDLES_DIR, CANDLE_SECONDS)


# one shared instance for the whole process
candles = _build()
