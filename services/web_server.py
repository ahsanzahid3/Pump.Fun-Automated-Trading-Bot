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
import threading
import time
import urllib.request
import urllib.error
import urllib.parse
from datetime import datetime, timezone, timedelta
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler

from config import PORT, API_BASE, BROWSER_HEADERS, TRADES_CSV_FILE, BASE_DIR
STATIC_DIR = os.path.join(BASE_DIR, "static")
from core.logger import log_buffer
from core.state import StateEngine
from services.execution_engine import ExecutionEngine


class ProxyHandler(SimpleHTTPRequestHandler):
    """HTTP request handler with API endpoints and static file serving."""

    # Class-level references injected at startup
    state: StateEngine = None
    execution_engine: ExecutionEngine = None
    csv_manager = None
    json_manager = None

    def do_GET(self):
        path = self.path.split("?")[0]  # strip query params

        if path.startswith("/api/coin/"):
            mint = path[len("/api/coin/"):].strip()
            self._proxy_coin(mint)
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
                if new_mode not in ("monitor", "execute"):
                    self._respond_json(400, {"error": "mode must be monitor or execute"})
                    return
                self.state.set_mode(new_mode)
                label = "⚡ EXECUTE MODE" if new_mode == "execute" else "  MONITOR MODE"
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
            if self.state.get_mode() != "execute":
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
        """Proxy /api/coin/<mint> → pump.fun API or cached price."""
        cached = self.state.get_price(mint)
        if cached:
            self._respond_json(200, cached)
            return

        self.state.add_mint_to_subscribe(mint)

        try:
            req = urllib.request.Request(API_BASE + mint, headers=BROWSER_HEADERS)
            with urllib.request.urlopen(req, timeout=10) as resp:
                body = resp.read()
            try:
                data = json.loads(body)
                mc = data.get("usd_market_cap") or data.get("market_cap") or 0.0
                ath = data.get("ath_usd_market_cap") or data.get("ath_market_cap") or mc
                if mc > 0:
                    self.state.update_price(mint, mc, ath)
            except Exception:
                pass
            self._respond(200, body, content_type="application/json")
        except urllib.error.HTTPError as e:
            self._respond(e.code, e.read() or b"{}", content_type="application/json")
        except Exception as exc:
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
        server = ThreadingHTTPServer(("localhost", PORT), ProxyHandler)
        print(f"  [HTTP] Starting server on http://localhost:{PORT}", flush=True)
        server.serve_forever()
