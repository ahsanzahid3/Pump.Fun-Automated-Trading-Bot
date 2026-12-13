#!/usr/bin/env python3
"""
services/web_server.py — Native API Framework (Decoupled Request Handlers)

Inherits from http.server.SimpleHTTPRequestHandler to handle application
requests. Maps explicit JSON communication pathways directly to memory frames
inside StateEngine, resolving random 404 connection bugs from background
browser requests.
"""

import json
import os
import sys
import threading
import time
import urllib.request
import urllib.error
import urllib.parse
from datetime import datetime, timezone, timedelta
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler

from config import (PORT, API_BASE, BROWSER_HEADERS, PUBLIC_WS_URI, IPFS_GATEWAYS,
                    PUBLIC_API_BASE, BROADCAST_WS_URI, CANDLES_DIR,
                    TRADES_CSV_FILE, BASE_DIR, WALLET_PUBKEY, PRICE_REFRESH_SECONDS)

LLMS_TXT = """# pumpapi trading terminal

Live pump.fun terminal: new tokens, watchlist, positions, entries and exits.
Everything the browser UI shows is available as JSON; no JavaScript is required.

## Endpoints

- GET /api/state          wallet, mode, settings, SOL price, positions, prices,
                          watchlist, recent closed trades, counters, candles directory
- GET /api/config         browser-facing endpoints (WebSocket URL, API base)
- GET /api/positions      open positions
- GET /api/settings       trading settings
- GET /api/wallet         wallet address and balance
- GET /api/mode           current mode
- GET /api/token-log      token event log
- GET /api/backend-logs   recent log lines

## Charts and OHLC

Candles are written to CANDLES_DIR (default data/candles), three files per token:

    <mint>.csv             closed 15s bars: t(ms),o,h,l,c,v,dev_pct,block0_pct
    <mint>.live.json       the forming bar
    <mint>.trades.jsonl    executed fills: {t, side, price, sol, sig}

dev_pct is the share of the 1e9 supply the creator bought at creation; block0_pct is
the share bought by everyone in the creation slot.

The chart app in ../renderer serves them as JSON, CSV and Markdown at
/token/<mint>, /api/token/candles, /api/token/candles.csv and /token/<mint>.md.
"""


def _respond_text(self, code, text, content_type="text/plain; charset=utf-8"):
    self._respond(code, text.encode("utf-8"), content_type=content_type)


STATIC_DIR = os.path.join(BASE_DIR, "static")
_META_CACHE = {}   # uri -> (fetched_at, parsed metadata), avoids refetching for 5 min


def _meta_candidates(uri: str) -> list:
    """Original URI plus every configured IPFS gateway for the same CID."""
    uri = (uri or "").strip()
    if uri.startswith("ipfs://"):
        path = uri[len("ipfs://"):]
        return [g.rstrip("/") + "/" + path for g in IPFS_GATEWAYS] + [uri]
    marker = "/ipfs/"
    idx = uri.find(marker)
    if idx == -1:
        return [uri]
    path = uri[idx + len(marker):]
    candidates = [uri] + [g.rstrip("/") + "/" + path for g in IPFS_GATEWAYS]
    return list(dict.fromkeys(candidates))
from core.logger import log_buffer
from core.state import StateEngine
from core import net
from services.execution_engine import ExecutionEngine


class ProxyHandler(SimpleHTTPRequestHandler):
    """HTTP request handler with API endpoints and static file serving."""

    # Keep-alive matters: with HTTP/1.0 every module request opened a new socket,
    # and a cold page load (15 parallel fetches) outran the accept queue, so the
    # browser got ERR_CONNECTION_REFUSED and the ES-module graph never completed.
    protocol_version = "HTTP/1.1"
    timeout = 60            # close idle keep-alive sockets

    # Class-level references injected at startup
    state: StateEngine = None
    execution_engine: ExecutionEngine = None
    csv_manager = None
    json_manager = None

    def end_headers(self):
        # The UI ships as static files that change between runs; never let the
        # browser keep an old module and silently lose new behaviour.
        path = self.path.split("?")[0].lower()
        if path == "/" or path.endswith((".html", ".js", ".css")):
            self.send_header("Cache-Control", "no-store, must-revalidate")
        super().end_headers()

    # ── connection lifecycle ────────────────────────────────────────────────
    # Browsers open speculative keep-alive sockets and drop them on navigation.
    # That surfaces as ConnectionAborted/Reset while we wait for a request line,
    # and socketserver would print a traceback for every one of them.
    def handle(self):
        try:
            super().handle()
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass

    def handle_one_request(self):
        try:
            super().handle_one_request()
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError, TimeoutError):
            self.close_connection = True

    def finish(self):
        try:
            super().finish()
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass

    def do_GET(self):
        path = self.path.split("?")[0]  # strip query params

        if path.startswith("/api/coin/"):
            mint = path[len("/api/coin/"):].strip()
            self._proxy_coin(mint)
        elif path == "/api/state":
            # One JSON snapshot of everything the UI shows, for bots and agents.
            try:
                positions = self.state.get_all_positions()
            except Exception:
                positions = {}
            try:
                prices = {mint: self.state.get_price(mint) for mint in list(positions) }
            except Exception:
                prices = {}
            try:
                counters = self.state.get_lifecycle_snapshot()
            except Exception:
                counters = {}
            self._respond_json(200, {
                "wallet": WALLET_PUBKEY,
                "mode": self.state.get_mode(),
                "settings": self.state.get_settings(),
                "solPrice": self.state.get_sol_price(),
                "positions": positions,
                "prices": prices,
                "watchlist": list(self.state.get_watchlist().keys()),
                "closed": self.state.get_closed_trades()[-50:],
                "counters": counters,
                "helius": self.state.helius_status(),
                "candlesDir": str(CANDLES_DIR),
            })
        elif path == "/llms.txt":
            self._respond_text(200, LLMS_TXT, "text/plain; charset=utf-8")
        elif path == "/api/candles":
            # Bars for one token, built from the 15s candle file the bot writes.
            # tf=15 returns the raw 15s bars; anything else aggregates to minutes.
            query = urllib.parse.urlparse(self.path).query
            params = urllib.parse.parse_qs(query)
            mint = (params.get("mint") or [""])[0].strip()
            try:
                tf_seconds = int(float((params.get("tf") or ["60"])[0] or 60))
            except ValueError:
                tf_seconds = 60
            tf_seconds = max(1, min(86400, tf_seconds))
            if not mint or "/" in mint or ".." in mint:
                self._respond_json(400, {"error": "mint required"})
                return
            csv_path = os.path.join(CANDLES_DIR, f"{mint}.csv")
            bars = []
            try:
                if os.path.exists(csv_path):
                    with open(csv_path, "r", encoding="utf-8") as fh:
                        next(fh, None)
                        for line in fh:
                            parts = line.strip().split(",")
                            if len(parts) < 6:
                                continue
                            try:
                                ms = int(float(parts[0]))
                                o, h, l, c, v = (float(parts[i]) for i in range(1, 6))
                            except ValueError:
                                continue
                            # buckets are keyed in ms, but bars are published in
                            # seconds — Lightweight Charts reads t as a UTC timestamp
                            bucket = ((ms // (tf_seconds * 1000)) * (tf_seconds * 1000)) // 1000
                            if bars and bars[-1]["t"] == bucket:
                                bar = bars[-1]
                                bar["h"] = max(bar["h"], h)
                                bar["l"] = min(bar["l"], l)
                                bar["c"] = c
                                bar["v"] += v
                            else:
                                bars.append({"t": bucket, "o": o, "h": h, "l": l, "c": c, "v": v})
            except OSError as exc:
                self._respond_json(500, {"error": str(exc)[:100]})
                return
            self._respond_json(200, {"mint": mint, "tf": tf_seconds, "bars": bars[-1500:], "source": "candles"})
        elif path == "/api/meta":
            query = urllib.parse.urlparse(self.path).query
            uri = (urllib.parse.parse_qs(query).get("uri") or [""])[0].strip()
            if not uri.lower().startswith(("http://", "https://", "ipfs://")):
                self._respond_json(400, {"error": "http(s) or ipfs uri required"})
                return
            hit = _META_CACHE.get(uri)
            if hit and time.time() - hit[0] < 300:
                self._respond_json(200, {"ok": True, "meta": hit[1]})
                return

            fields = ("name", "symbol", "description", "twitter", "telegram", "website",
                      "createdOn", "created_on", "launchpad", "platform")
            last_error = "no candidates"
            for candidate in _meta_candidates(uri):
                try:
                    req = urllib.request.Request(candidate, headers=BROWSER_HEADERS)
                    with net.urlopen(req, timeout=8) as resp:
                        raw = resp.read(65536)
                    data = json.loads(raw.decode("utf-8", "replace"))
                    meta = {k: data[k] for k in fields if data.get(k)}
                    _META_CACHE[uri] = (time.time(), meta)
                    self._respond_json(200, {"ok": True, "meta": meta, "source": candidate})
                    return
                except Exception as exc:
                    last_error = str(exc)[:120]
            self._respond_json(502, {"error": last_error})
        elif path == "/api/config":
            self._respond_json(200, {
                "wsUri": PUBLIC_WS_URI,
                "apiBase": PUBLIC_API_BASE,
                "broadcastWsUri": BROADCAST_WS_URI,
                "candlesDir": str(CANDLES_DIR),
            })
        elif path == "/api/mode":
            self._respond_json(200, {
                "mode": self.state.get_mode(),
                "open_positions": len(self.state.get_all_positions()),
            })
        elif path == "/api/wallet":
            try:
                data = self.execution_engine.fetch_wallet_data()
                self._respond_json(200, data)
            except Exception as exc:
                self._respond_json(502, {"error": str(exc)})
        elif path == "/api/prewarm":
            threading.Thread(target=self.execution_engine._prewarm_connection, daemon=True).start()
            self._respond_json(200, {"ok": True})
        elif path == "/api/settings":
            self._respond_json(200, self.state.get_settings())
        elif path == "/api/positions":
            snapshot = {}
            for mint, p in self.state.get_all_positions().items():
                snapshot[mint] = {
                    "symbol": p.get("symbol", "?"),
                    "buy_sol": p.get("buy_sol", 0),
                    "mc_at_buy": p.get("mc_at_buy", 0),
                    "mc_confirmed": p.get("mc_confirmed"),
                    "peak_mc": p.get("peak_mc", 0),
                    "stop_mc": p.get("stop_mc", 0),
                    "target_mc": p.get("target_mc", 0),
                    "closing": p.get("closing", False),
                    "buy_sig": p.get("buy_sig", ""),
                    "buy_time": p.get("buy_time", ""),
                }
            self._respond_json(200, snapshot)
        elif path == "/api/bounty-tokens":
            self._respond_json(200, {
                "mints": self.state.get_bounty_mints(),
                "tokens": self.state.get_all_bounty_tokens(),
            })
        elif path == "/api/has-bounty":
            query = urllib.parse.urlparse(self.path).query
            params = urllib.parse.parse_qs(query)
            mint = params.get("mint", [""])[0].strip().lower()
            if not mint:
                self._respond_json(400, {"error": "mint query param required"})
                return
            has = self.state.has_bounty(mint)
            info = self.state.get_bounty_token(mint) if has else None
            self._respond_json(200, {"has_bounty": has, "info": info})
        elif path == "/api/backend-logs":
            query = urllib.parse.urlparse(self.path).query
            params = urllib.parse.parse_qs(query)
            since_id = int(params.get("since", [0])[0])
            self._respond_json(200, {"logs": log_buffer.get_since(since_id)})
        elif path == "/api/removed":
            self._respond_json(200, self.state.get_removed_tokens())
        elif path == "/api/token-log":
            snapshot = self.state.get_lifecycle_snapshot()
            snapshot.sort(key=lambda r: r.get("timestamp", ""))
            self._respond_json(200, snapshot)
        else:
            # Serve static files from parent directory
            super().do_GET()

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", "0")   # keep-alive needs a framing header
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length) if length > 0 else b""

        path = self.path.split("?")[0]

        if path == "/api/log-trade":
            try:
                trade = json.loads(body)
                self._save_trade(trade)
                self._respond_json(200, {"ok": True})
            except Exception as exc:
                self._respond_json(400, {"error": str(exc)})

        elif path == "/api/mode":
            try:
                payload = json.loads(body)
                new_mode = payload.get("mode", "").lower()
                if new_mode not in ("monitor", "manual", "execute"):
                    self._respond_json(400, {"error": "mode must be monitor, manual or execute"})
                    return
                self.state.set_mode(new_mode)
                label = {"execute": "⚡ EXECUTE MODE", "manual": "✋ MANUAL MODE"}.get(new_mode, "  MONITOR MODE")
                print(f"\n  ┌─ Mode changed → {label}", flush=True)
                self._respond_json(200, {"ok": True, "mode": new_mode})
            except Exception as exc:
                self._respond_json(400, {"error": str(exc)})

        elif path == "/api/settings":
            try:
                if not body:
                    self._respond_json(400, {"error": "empty body"})
                    return
                payload = json.loads(body)
                self.state.update_settings(payload)
                print(f"  [SETTINGS] Updated: {payload}", flush=True)
                self._respond_json(200, {"ok": True, "settings": payload})
            except Exception as exc:
                self._respond_json(400, {"error": str(exc)})

        elif path == "/api/execute-buy":
            if self.state.get_mode() not in ("execute", "manual"):
                self._respond_json(403, {"error": "Not in execute mode"})
                return
            try:
                payload = json.loads(body)
                mint = payload.get("mint", "").strip()
                symbol = payload.get("symbol", "?")
                mc_usd = float(payload.get("mc", 0))
                if not mint:
                    self._respond_json(400, {"error": "mint required"})
                    return
                if self.state.has_position(mint):
                    self._respond_json(409, {"error": "Already in position", "mint": mint})
                    return
                result_box = [None]
                def _do():
                    result_box[0] = self.execution_engine.execute_buy(mint, symbol, mc_usd)
                t = threading.Thread(target=_do, daemon=True)
                t.start()
                t.join(timeout=35)
                result = result_box[0] or {"error": "timeout"}
                status = 200 if result.get("signature") else 500
                self._respond_json(status, result)
            except Exception as exc:
                self._respond_json(400, {"error": str(exc)})

        elif path == "/api/execute-sell":
            if self.state.get_mode() != "execute":
                self._respond_json(403, {"error": "Not in execute mode"})
                return
            try:
                payload = json.loads(body)
                mint = payload.get("mint", "").strip()
                mc_usd = float(payload.get("mc", 0))
                if not mint:
                    self._respond_json(400, {"error": "mint required"})
                    return
                if not self.state.has_position(mint):
                    self._respond_json(404, {"error": "No open position for this mint"})
                    return
                result_box = [None]
                def _do():
                    result_box[0] = self.execution_engine.execute_sell(mint, mc_usd)
                t = threading.Thread(target=_do, daemon=True)
                t.start()
                t.join(timeout=35)
                result = result_box[0] or {"error": "timeout"}
                status = 200 if result.get("signature") else 500
                self._respond_json(status, result)
            except Exception as exc:
                self._respond_json(400, {"error": str(exc)})

        elif path == "/api/execute-sell-all":
            if self.state.get_mode() != "execute":
                self._respond_json(403, {"error": "Not in execute mode"})
                return
            try:
                positions = list(self.state.get_all_positions().keys())
                if not positions:
                    self._respond_json(200, {"ok": True, "message": "No open positions"})
                    return
                print(f"  🚨 [PANIC] Panic Sell All triggered for {len(positions)} positions!", flush=True)
                results = {}
                threads = []
                def _sell(m):
                    cached = self.state.get_price(m)
                    price = cached.get("usd_market_cap", 0.0) if cached else 0.0
                    if price == 0.0:
                        pos = self.state.get_position(m)
                        price = pos.get("mc_at_buy", 25000.0) if pos else 25000.0
                    results[m] = self.execution_engine.execute_sell(m, price)
                for m in positions:
                    t = threading.Thread(target=_sell, args=(m,), daemon=True)
                    threads.append(t)
                    t.start()
                for t in threads:
                    t.join()
                self._respond_json(200, {"ok": True, "results": results})
            except Exception as exc:
                self._respond_json(500, {"error": str(exc)})

        elif path == "/api/validate-metadata":
            try:
                payload = json.loads(body)
                uri = (payload.get("uri") or "").strip()
                mint = (payload.get("mint") or "").strip()
                symbol = (payload.get("symbol") or "?").strip()
                cname = (payload.get("coin_name") or symbol).strip()
                csym = (payload.get("coin_symbol") or symbol).strip()
                if not uri or not mint:
                    self._respond_json(400, {"error": "uri and mint required"})
                    return
                # Use the metadata worker's validation function
                from services.metadata_worker import MetadataWorker
                mw = MetadataWorker(self.state, self.csv_manager, self.json_manager)
                allowed, reason, detail = mw._check_token_metadata(uri, symbol, cname, csym)
                self._respond_json(200, {
                    "allowed": allowed,
                    "reason": reason,
                    "detail": detail[:200],
                })
            except Exception as exc:
                self._respond_json(500, {"error": str(exc)})

        elif path == "/api/removed":
            try:
                payload = json.loads(body)
                tokens_list = payload if isinstance(payload, list) else [payload]
                for t in tokens_list:
                    row = {
                        "timestamp": t.get("removed_at", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")),
                        "symbol": t.get("symbol", "?"),
                        "mint": t.get("mint", ""),
                        "final_mc": t.get("final_mc", 0),
                        "peak_ath": t.get("peak_ath", 0),
                        "reason": t.get("reason", ""),
                    }
                    self.csv_manager.append_removed(row)
                    self.state.append_removed_token(row)
                self._respond_json(200, {"ok": True})
            except Exception as exc:
                self._respond_json(400, {"error": str(exc)})

        else:
            self._respond_json(404, {"error": "not found"})

    # ── Internal Helpers ─────────────────────────────────────────────────────

    def _proxy_coin(self, mint: str):
        """Proxy /api/coin/<mint>: cached price while fresh, else re-read."""
        cached = self.state.get_price(mint)
        if cached:
            age = time.time() - cached.get("last_updated", 0)
            if age < PRICE_REFRESH_SECONDS:
                self._respond_json(200, cached)
                return

        self.state.add_mint_to_subscribe(mint)

        try:
            req = urllib.request.Request(API_BASE + mint, headers=BROWSER_HEADERS)
            with net.urlopen(req, timeout=10) as resp:
                body = resp.read()
            try:
                data = json.loads(body)
                mc = data.get("usd_market_cap") or data.get("market_cap") or 0.0
                if not mc and data.get("marketCapSol"):
                    mc = float(data["marketCapSol"]) * (self.state.get_sol_price() or 0.0)
                ath = data.get("ath_usd_market_cap") or data.get("ath_market_cap") or mc
                if mc > 0:
                    self.state.update_price(mint, mc, ath)
                    # hand the UI the fields it expects, whoever supplied them
                    data["usd_market_cap"] = mc
                    data["ath_usd_market_cap"] = ath
                    body = json.dumps(data).encode()
            except Exception:
                pass
            self._respond(200, body, content_type="application/json")
        except urllib.error.HTTPError as e:
            if cached:
                self._respond_json(200, cached)
                return
            self._respond(e.code, e.read() or b"{}", content_type="application/json")
        except Exception as exc:
            if cached:
                self._respond_json(200, cached)
                return
            self._respond_json(502, {"error": str(exc)})

    def _save_trade(self, trade: dict):
        """Append one trade row to winners_losers.csv."""
        UTC5 = timezone(timedelta(hours=5))
        now_str = datetime.now(UTC5).strftime("%Y-%m-%d %H:%M:%S")
        fieldnames = ["Symbol", "Mint", "Result", "Sell Reason", "Entry MC", "Exit MC",
                       "Hit $25k At", "Hit $35k At",
                       "Time Slot (UTC+5)", "Creator Wallet", "SOL Amount", "Saved At"]
        file_exists = os.path.isfile(TRADES_CSV_FILE) and os.path.getsize(TRADES_CSV_FILE) > 0
        import csv
        with open(TRADES_CSV_FILE, mode="a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
            if not file_exists:
                writer.writeheader()
            writer.writerow({
                "Symbol": trade.get("symbol", "?"),
                "Mint": trade.get("mint", ""),
                "Result": trade.get("result", ""),
                "Sell Reason": trade.get("sellReason", ""),
                "Entry MC": trade.get("entryMc", ""),
                "Exit MC": trade.get("exitMc", ""),
                "Hit $25k At": trade.get("hit25kAt", ""),
                "Hit $35k At": trade.get("hit35kAt", ""),
                "Time Slot (UTC+5)": trade.get("timeSlot", ""),
                "Creator Wallet": trade.get("traderPublicKey", ""),
                "SOL Amount": trade.get("solAmount", ""),
                "Saved At": now_str,
            })

    def _respond_json(self, status: int, data):
        body = json.dumps(data).encode()
        self._respond(status, body, content_type="application/json")

    def _respond_text(self, status: int, text: str, content_type: str = "text/plain; charset=utf-8"):
        self._respond(status, text.encode("utf-8"), content_type=content_type)

    def _respond(self, status: int, body: bytes, content_type: str = "application/json"):
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionAbortedError, BrokenPipeError):
            pass

    def log_message(self, fmt, *args):
        try:
            if args and int(str(args[1])) >= 400:
                print(f"  [HTTP {args[1]}] {args[0]}", flush=True)
        except (ValueError, IndexError):
            pass


class PortalHTTPServer(ThreadingHTTPServer):
    """HTTP server tuned for a browser's parallel module fetches.

    The stdlib default accept queue is 5; a cold page load opens ~15 connections
    at once and the surplus is refused (ERR_CONNECTION_REFUSED), which leaves the
    ES-module graph incomplete and the dashboard never boots.
    """
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 256

    def handle_error(self, request, client_address):
        """Client disconnects are normal; do not print a traceback for them."""
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


class WebServer:
    """Manages the HTTP server lifecycle."""

    def __init__(self, state: StateEngine, execution_engine: ExecutionEngine,
                 csv_manager, json_manager):
        ProxyHandler.state = state
        ProxyHandler.execution_engine = execution_engine
        ProxyHandler.csv_manager = csv_manager
        ProxyHandler.json_manager = json_manager

    def run(self):
        """Start the HTTP server (blocking)."""
        os.chdir(STATIC_DIR)  # serve static files from static/
        server = PortalHTTPServer(("localhost", PORT), ProxyHandler)
        print(f"  [HTTP] Starting server on http://localhost:{PORT}", flush=True)
        server.serve_forever()
