#!/usr/bin/env python3
"""
scripts/repair_candles.py — enforce the candle rules on stored OHLC.

Rules (all timeframes):
  - body = open..close, wicks = high/low; high >= max(o,c), low <= min(o,c)
  - a candle opens at the previous candle's close
  - skipped buckets become flat candles at that close

Rewrites <CANDLES_DIR>/*.csv in place (atomically). Idempotent: running it twice
changes nothing the second time. Prints a per-file summary and a total.
"""

import os
import sys
import tempfile
from pathlib import Path

HEADER = "t,o,h,l,c,v,dev_pct,block0_pct\n"


def load_rows(path: Path):
    rows = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            parts = line.strip().split(",")
            if len(parts) < 6 or not parts[0].strip().isdigit():
                continue
            try:
                t = int(parts[0])
                o, h, l, c, v = (float(parts[i]) for i in range(1, 6))
            except ValueError:
                continue
            dev = parts[6] if len(parts) > 6 else ""
            b0 = parts[7] if len(parts) > 7 else ""
            rows.append({"t": t, "o": o, "h": h, "l": l, "c": c, "v": v,
                         "dev": dev, "b0": b0})
    rows.sort(key=lambda r: r["t"])
    return rows


def repair(rows, step_ms=15_000):
    """Return (bars, added, corrected)."""
    out = []
    added = 0
    corrected = 0

    for row in rows:
        if out and row["t"] <= out[-1]["t"]:
            continue                                   # duplicate bucket
        prev = out[-1] if out else None

        if prev is not None:
            expected = prev["t"] + step_ms
            while expected < row["t"]:                 # fill the gap flat
                out.append({"t": expected, "o": prev["c"], "h": prev["c"],
                            "l": prev["c"], "c": prev["c"], "v": 0.0,
                            "dev": prev["dev"], "b0": prev["b0"]})
                prev = out[-1]
                expected += step_ms
                added += 1
            if row["o"] != prev["c"]:
                row["o"] = prev["c"]
                corrected += 1

        body_hi = max(row["o"], row["c"])
        body_lo = min(row["o"], row["c"])
        if row["h"] < body_hi:
            row["h"] = body_hi
            corrected += 1
        if row["l"] > body_lo:
            row["l"] = body_lo
            corrected += 1

        out.append(row)
    return out, added, corrected


def write_atomic(path: Path, rows):
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(HEADER)
            for r in rows:
                fh.write("{t},{o},{h},{l},{c},{v},{dev},{b0}\n".format(
                    t=r["t"], o=round(r["o"], 8), h=round(r["h"], 8),
                    l=round(r["l"], 8), c=round(r["c"], 8), v=round(r["v"], 9),
                    dev=r["dev"], b0=r["b0"],
                ))
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def main():
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else (
        Path(__file__).resolve().parent.parent / "data" / "candles")
    if not root.exists():
        print(f"no candle directory at {root}")
        return 1

    files = sorted(root.glob("*.csv"))
    total_added = total_fixed = touched = 0

    for path in files:
        rows = load_rows(path)
        if not rows:
            continue
        fixed, added, corrected = repair(rows)
        if added or corrected:
            write_atomic(path, fixed)
            touched += 1
            total_added += added
            total_fixed += corrected
            print(f"  {path.name[:14]}…  +{added} flat, {corrected} fixed")

    print(f"\nfiles: {len(files)} | rewritten: {touched} | "
          f"flat candles added: {total_added} | bars corrected: {total_fixed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
