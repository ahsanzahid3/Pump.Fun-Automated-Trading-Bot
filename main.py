#!/usr/bin/env python3
"""
main.py — System Bootstrapper, Thread Orchestrator & Signal Handler

The single entry point for the pump_terminal system. Instantiates the central
StateEngine, launches all background components, and runs the HTTP server on
the main thread. Traps OS termination signals for clean shutdown.
"""

import asyncio
import csv
import json
import os
import signal
import sys
import threading
import time
import urllib.request
import webbrowser

from config import (
    PORT, SCRIPT_DIR, BASE_DIR, DATA_DIR, WALLET_PUBKEY, COINGECKO_URL,
    HELIUS_KEYS_PATH, BLACKLIST_CSV, BLACKLIST_SOURCES,
    BROWSER_HEADERS, resolve_master_wallet_paths,
)
from core.logger import install as install_logger, log_buffer
from core.state import StateEngine
from storage.csv_manager import CsvManager
from storage.json_manager import JsonManager
from services.web_server import WebServer
from services.metadata_worker import MetadataWorker
from services.execution_engine import ExecutionEngine
from services.price_broadcaster import PriceBroadcaster
from streams.pumpportal_stream import PumpPortalStream
from streams.pumpdev_stream import PumpDevStream
from streams.helius_stream import HeliusStream


# ══════════════════════════════════════════════════════════════════════════════
# BOOTSTRAP
# ══════════════════════════════════════════════════════════════════════════════

def _force_utf8():
    """Force UTF-8 encoding on Windows."""
    if not sys.platform.startswith("win"):
        return
    try:
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    except AttributeError:
        pass


def _load_helius_keys(state: StateEngine):
    """Load Helius API keys from Helius.txt into state."""
    if not os.path.exists(HELIUS_KEYS_PATH):
        print("  [HELIUS] Helius.txt not found — using embedded key", flush=True)
        return
    with open(HELIUS_KEYS_PATH, "r") as f:
        keys = [l.strip() for l in f if l.strip()]
    if keys:
        state.load_helius_keys(keys)
        print(f"  [HELIUS] Loaded {len(keys)} API keys from Helius.txt", flush=True)


def _load_master_wallets(state: StateEngine):
    """Load pre-computed master wallet data into state."""
    paths = resolve_master_wallet_paths()
    for p in paths:
        norm = os.path.normpath(p)
        if os.path.exists(norm):
            try:
                with open(norm, "r") as f:
                    data = json.load(f)
                mw = data.get("master_wallets", {})
                funder_map = {}
                master_set = set()
                for funder, info in mw.items():
                    master_set.add(funder)
                    for w in info.get("wallets", []):
                        funder_map[w] = funder
                state.load_master_wallets(funder_map, master_set)
                print(f"  [MASTER FILTER] Loaded {len(mw)} master wallets "
                      f"({len(funder_map)} creator→funder mappings)", flush=True)
                return
            except Exception as exc:
                print(f"  [MASTER FILTER] Error loading {norm}: {exc}", flush=True)
    print("  [MASTER FILTER] No master_wallets.json found — filter disabled", flush=True)


def _load_blacklist_csvs(state: StateEngine, csv_mgr: CsvManager):
    """Load combined_blacklist.csv into state; auto-merge from sources if needed."""
    combined_path = BLACKLIST_CSV

    if not os.path.exists(combined_path):
        _merge_blacklist_sources(state, csv_mgr)

    count_wallets = 0
    count_mints = 0

    if os.path.exists(combined_path):
        try:
            with open(combined_path, "r", encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    wallet = (row.get("wallet") or "").strip()
                    wtype = (row.get("type") or "").strip()
                    mint = (row.get("mint") or "").strip()
                    if wallet and wtype in ("creator", "master", "funded"):
                        state.blacklist_creator(wallet)
                        count_wallets += 1
                    if mint:
                        state.blacklist_mint(mint)
                        count_mints += 1
            print(f"  [BLACKLIST] Loaded {count_wallets} wallets + {count_mints} mints", flush=True)
        except Exception as exc:
            print(f"  [BLACKLIST] Error: {exc}", flush=True)

    print(f"  [BLACKLIST] {state.get_blacklisted_creators_count()} total blacklisted wallets", flush=True)


def _merge_blacklist_sources(state: StateEngine, csv_mgr: CsvManager):
    """Merge master_wallets.csv, funded_wallets_by_master.csv into combined."""
    combined_rows = []
    seen_wallets = set()

    # Use BLACKLIST_SOURCES from config (points to data/)
    sources = BLACKLIST_SOURCES

    # Runtime persisted blacklist.csv (if exists)
    bl_path = sources[0] if len(sources) > 0 else os.path.join(DATA_DIR, "blacklist.csv")
    if os.path.exists(bl_path):
        with open(bl_path, "r", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                wallet = (row.get("wallet") or "").strip()
                wtype = (row.get("type") or "").strip()
                mint = (row.get("mint") or "").strip()
                combined_rows.append({
                    "timestamp": (row.get("timestamp") or "").strip(),
                    "symbol": (row.get("symbol") or "").strip(),
                    "wallet": wallet, "type": wtype, "mint": mint,
                    "reason": (row.get("reason") or "").strip(),
                })
                if wallet:
                    seen_wallets.add(wallet)

    # Funded wallets
    fw_path = sources[1] if len(sources) > 1 else os.path.join(DATA_DIR, "funded_wallets_by_master.csv")
    if os.path.exists(fw_path):
        with open(fw_path, "r", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                creator = (row.get("Creator Wallet") or "").strip()
                master = (row.get("Funded By (Master)") or "").strip()
                sample = (row.get("Sample Token") or "").strip()
                if creator and creator not in seen_wallets:
                    combined_rows.append({"timestamp": "", "symbol": sample,
                                          "wallet": creator, "type": "creator", "mint": "",
                                          "reason": "funded_by_master"})
                    seen_wallets.add(creator)
                if master and master not in seen_wallets:
                    combined_rows.append({"timestamp": "", "symbol": "",
                                          "wallet": master, "type": "master", "mint": "",
                                          "reason": "master_wallet"})
                    seen_wallets.add(master)

    # Master wallets
    mw_path = sources[2] if len(sources) > 2 else os.path.join(DATA_DIR, "master_wallets.csv")
    if os.path.exists(mw_path):
        with open(mw_path, "r", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                master = (row.get("Master Wallet") or "").strip()
                if master and master not in seen_wallets:
                    combined_rows.append({"timestamp": "", "symbol": "",
                                          "wallet": master, "type": "master", "mint": "",
                                          "reason": "master_wallet"})
                    seen_wallets.add(master)

    csv_mgr.merge_blacklist_sources(combined_rows)
    print(f"  [BLACKLIST] Created combined_blacklist.csv with {len(combined_rows)} rows", flush=True)


def _load_seen_socials(state: StateEngine, json_mgr: JsonManager):
    """Load seen social URLs from disk."""
    websites, twitters = json_mgr.load_seen_socials()
    state.load_seen_socials_data(websites, twitters)
    print(f"  [SOCIALS] Loaded {len(websites)} websites, {len(twitters)} twitters", flush=True)


def _fetch_sol_price(state: StateEngine):
    """Fetch SOL/USD price once at startup."""
    try:
        req = urllib.request.Request(COINGECKO_URL, headers=BROWSER_HEADERS)
        with urllib.request.urlopen(req, timeout=10) as resp:
            fetched = json.loads(resp.read()).get("solana", {}).get("usd", 0.0)
            if fetched > 0:
                state.set_sol_price(fetched)
        print(f"  [SOL] Price: ${state.get_sol_price():.2f}", flush=True)
    except Exception as exc:
        print(f"  [SOL] Price fetch failed ({exc}) — using ${state.get_sol_price():.2f}", flush=True)


# ── Terminal Key Listener ────────────────────────────────────────────────────
def _terminal_key_listener(state: StateEngine):
    """Non-blocking key listener — M=Monitor, E=Execute, T=Show settings, +/-=Amount."""
    if not sys.stdin.isatty():
        return

    if sys.platform.startswith("win"):
        try:
            import msvcrt
            while True:
                if msvcrt.kbhit():
                    raw = msvcrt.getch()
                    try:
                        key = raw.decode("utf-8", errors="ignore").upper()
                    except Exception:
                        key = ""
                    if key == "M":
                        state.set_mode("monitor")
                        print("  ┌─ Mode changed →   MONITOR MODE  (press E for Execute)", flush=True)
                    elif key == "E":
                        state.set_mode("execute")
                        print("  ┌─ Mode changed → ⚡ EXECUTE MODE  (press M for Monitor)", flush=True)
                    elif key == "T":
                        s = state.get_settings()
                        print(f"\n  ── Trade Settings ──", flush=True)
                        print(f"  Buy Amount  : {s['buy_amount_sol']} SOL", flush=True)
                        print(f"  Entry MC    : ${s['entry_mc_usd']:,}", flush=True)
                        print(f"  Stop Loss   : {s['stop_loss_pct']}%", flush=True)
                        print(f"  Buy Delay   : {s['buy_delay_seconds']}s", flush=True)
                        print(f"  Jito Tip    : {s['jito_tip_sol']} SOL", flush=True)
                        print(f"  Priority Fee: {s['priority_fee_sol']} SOL", flush=True)
                    elif key == "+" or key == "=":
                        cur = state.get_setting("buy_amount_sol") or 0.007
                        cur = round(min(cur + 0.001, 10.0), 4)
                        state.update_settings({"buy_amount_sol": cur})
                        print(f"  [TRADE SIZE] Increased to {cur} SOL", flush=True)
                    elif key == "-" or key == "_":
                        cur = state.get_setting("buy_amount_sol") or 0.007
                        cur = round(max(cur - 0.001, 0.001), 4)
                        state.update_settings({"buy_amount_sol": cur})
                        print(f"  [TRADE SIZE] Decreased to {cur} SOL", flush=True)
                time.sleep(0.05)
        except Exception:
            pass


# ── Periodic Savers ─────────────────────────────────────────────────────────
def _social_saver_loop(state: StateEngine, json_mgr: JsonManager):
    """Periodically persist seen social URLs."""
    while True:
        time.sleep(60)
        websites, twitters = state.get_seen_socials()
        json_mgr.save_seen_socials(websites, twitters)


def _token_log_saver_loop(state: StateEngine, csv_mgr: CsvManager):
    """Periodically flush token lifecycle data to CSV."""
    while True:
        time.sleep(3)
        if state.is_lifecycle_dirty():
            snapshot = state.get_lifecycle_snapshot()
            try:
                csv_mgr.save_token_log(snapshot)
                state.clear_lifecycle_dirty()
            except Exception:
                pass


# ══════════════════════════════════════════════════════════════════════════════
# MAIN ENTRY POINT
# ══════════════════════════════════════════════════════════════════════════════

async def main():
    # ── Phase 1: Core Infrastructure ────────────────────────────────────────
    _force_utf8()
    install_logger()

    state = StateEngine()
    csv_mgr = CsvManager()
    json_mgr = JsonManager()
    execution_engine = ExecutionEngine(state, csv_mgr, json_mgr)
    web_server = WebServer(state, execution_engine, csv_mgr, json_mgr)

    # ── Phase 2: Load Data ──────────────────────────────────────────────────
    _load_helius_keys(state)
    _load_master_wallets(state)
    _load_blacklist_csvs(state, csv_mgr)
    _load_seen_socials(state, json_mgr)
    _fetch_sol_price(state)

    # ── Phase 3: Launch Background Services ─────────────────────────────────
    # Metadata validator thread pool
    mw = MetadataWorker(state, csv_mgr, json_mgr, num_workers=2)
    mw.start()

    # Terminal key listener
    threading.Thread(target=_terminal_key_listener, args=(state,), daemon=True).start()

    # Periodic savers
    threading.Thread(target=_social_saver_loop, args=(state, json_mgr), daemon=True).start()
    threading.Thread(target=_token_log_saver_loop, args=(state, csv_mgr), daemon=True).start()

    # ── Phase 4: Print Banner ───────────────────────────────────────────────
    print()
    print("═" * 60)
    print("  Pump.fun Terminal — Modular Architecture")
    print("═" * 60)
    print(f"  Dashboard   →  http://localhost:{PORT}")
    print(f"  Wallet      →  {WALLET_PUBKEY[:12]}…{WALLET_PUBKEY[-6:]}")
    print("─" * 60)
    print("  ● MONITOR MODE  (press E to switch to Execute Mode)")
    print("─" * 60)
    print("  Keys: M = Monitor   E = Execute   T = Settings   +/- = Trade Size")
    print("  Press Ctrl+C to stop.")
    print()

    # ── Phase 5: Launch Concurrent Streams + Server ─────────────────────────
    http_thread = threading.Thread(target=web_server.run, daemon=True)
    http_thread.start()

    await asyncio.sleep(0.8)
    webbrowser.open(f"http://localhost:{PORT}")

    # Create stream instances with references
    broadcaster = PriceBroadcaster()
    pumpportal = PumpPortalStream(state, csv_mgr)
    pumpdev = PumpDevStream(state, broadcaster)
    helius = HeliusStream(state, execution_engine)

    # Run all coroutines concurrently
    await asyncio.gather(
        pumpportal.run(),
        pumpdev.run(),
        helius.run(),
        execution_engine.run(),
        broadcaster.run(),
    )


# ══════════════════════════════════════════════════════════════════════════════
# SIGNAL HANDLING
# ══════════════════════════════════════════════════════════════════════════════

def _signal_handler(sig, frame):
    """Handle SIGINT/SIGTERM for clean shutdown."""
    print("\n  [SHUTDOWN] Received signal, flushing state…", flush=True)
    # State is flushed periodically by saver threads; one final try here
    try:
        from storage.json_manager import JsonManager
        jm = JsonManager()
        # Can't easily access state here in signal context — savers handle it
    except Exception:
        pass
    print("  [SHUTDOWN] Complete. Goodbye.", flush=True)
    sys.exit(0)


if __name__ == "__main__":
    signal.signal(signal.SIGINT, _signal_handler)
    signal.signal(signal.SIGTERM, _signal_handler)

    if sys.platform.startswith("win") and sys.version_info < (3, 12):
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n  Stopped.", flush=True)
