"""
server.py — the AYTalgo local web server (stdlib ThreadingHTTPServer).

  GET  /                → dashboard (web/index.html)
  GET  /api/state       → full snapshot (account, positions, agents, engine, events)
  GET  /api/stream      → Server-Sent Events: pushes the snapshot every 1.5 s
  POST /api/...         → commands (connect, settings, engine start/stop, scan,
                          approve/reject, llm test, strategy parse, backtest, ...)
"""
from __future__ import annotations

import json
import mimetypes
import os
import queue
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import backtest as bt
from . import config, llm, risk, strategies
from .agents import ALL_AGENTS, FEED, RESEARCHER, RISK_MANAGER, agents_snapshot, session_now, SESSION_LABEL
from .engine import ENGINE
from .mt5link import LINK, MT5Error
from .store import STORE

START_TS = time.time()
_STATE_LOCK = threading.RLock()
_state_cache = {"ts": 0.0, "data": None}
_acct_cache = {"ts": 0.0, "data": None}
_pos_cache = {"ts": 0.0, "data": None}
_quote_cache = {"ts": 0.0, "data": {}}


# ---------------------------------------------------------------------------
# state builder
# ---------------------------------------------------------------------------
def _cached_account(ttl: float = 1.2) -> dict:
    now = time.time()
    if _acct_cache["data"] is not None and now - _acct_cache["ts"] < ttl:
        return _acct_cache["data"]
    try:
        acc = LINK.account() if LINK.connected else {}
    except Exception:
        acc = {}
    _acct_cache.update({"ts": now, "data": acc})
    return acc


def _cached_positions(ttl: float = 1.5) -> list:
    now = time.time()
    if _pos_cache["data"] is not None and now - _pos_cache["ts"] < ttl:
        return _pos_cache["data"]
    try:
        pos = LINK.positions() if LINK.connected else []
    except Exception:
        pos = []
    _pos_cache.update({"ts": now, "data": pos})
    return pos


def _quotes(settings: dict) -> dict:
    """Live bid/ask for the watchlist (short TTL)."""
    now = time.time()
    if now - _quote_cache["ts"] < 4.0 and _quote_cache["data"]:
        return _quote_cache["data"]
    out = dict(_quote_cache["data"] or {})
    if LINK.connected:
        for sym in (settings.get("market", {}).get("watchlist") or [])[:12]:
            try:
                p = FEED.price(sym)
                if p:
                    bid, ask = float(p.get("bid") or 0), float(p.get("ask") or 0)
                    out[sym] = {"bid": bid, "ask": ask, "price": (bid + ask) / 2,
                                "spread": round(max(0.0, ask - bid), 6)}
            except Exception:
                continue
    _quote_cache.update({"ts": now, "data": out})
    return out


def snapshot_state(light: bool = False) -> dict:
    with _STATE_LOCK:
        now = time.time()
        if not light and _state_cache["data"] is not None and now - _state_cache["ts"] < 0.8:
            return _state_cache["data"]
        s = config.settings()
        acc = _cached_account()
        pos = _cached_positions()
        eng = ENGINE.snapshot()
        trades_open = STORE.open_trades()
        closed = STORE.closed_trades()[-60:]
        state = {
            "ts": now,
            "app": {"name": config.APP_NAME, "version": config.VERSION,
                    "uptime": round(now - START_TS, 1), "root": config.ROOT},
            "link": LINK.status(),
            "account": acc,
            "positions": pos,
            "pending_orders": [],
            "engine": eng,
            "agents": agents_snapshot(),
            "trades": {"open": trades_open, "closed": closed, "stats": STORE.trade_stats()},
            "events": STORE.recent(90),
            "settings": config.redact(s),
            "market": eng.get("last_market") or {},
            "quotes": _quotes(s),
            "clock": {"utc": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()),
                      "local": time.strftime("%Y-%m-%d %H:%M:%S"),
                      "session": session_now(), "session_label": SESSION_LABEL[session_now()]},
            "strategies": [{"id": k, **{kk: vv for kk, vv in v.items() if kk != "desc"}, "desc": v["desc"]}
                           for k, v in strategies.STRATEGIES.items()],
            "risk_state": RISK_MANAGER.tracker.state(float(acc.get("equity") or 0)) if acc else {},
        }
        if not light:
            _state_cache.update({"ts": now, "data": state})
        return state


# ---------------------------------------------------------------------------
# command handlers
# ---------------------------------------------------------------------------
def do_connect(body: dict) -> dict:
    mt5 = dict(config.settings().get("mt5", {}))
    for k in ("login", "password", "server", "mode", "terminal_path", "mcp_command"):
        if k in body and body[k] not in (None, "", "••••••••"):
            mt5[k] = body[k]
    config.patch_settings({"mt5": mt5})
    mode = body.get("backend") or "auto"
    st = LINK.connect(cfg=mt5, mode=mode, force=True)
    out = {"ok": bool(st.get("connected")), **st}
    if st.get("connected"):
        try:
            out["account"] = LINK.account()
        except Exception as exc:
            out["account_error"] = str(exc)
        config.patch_settings({"mt5": {"connected": True}})
        STORE.emit("system", f"MT5 connected via {st['mode'].upper()} backend "
                             f"({st.get('server_info', {}).get('name', '?')})", "engine", "success")
    else:
        STORE.emit("error", f"MT5 connection failed: {st.get('error')}", "engine", "error")
    return out


def do_settings(body: dict) -> dict:
    cur = config.settings()
    patch = dict(body or {})
    # never overwrite a secret with the mask
    for section, key in (("mt5", "password"), ("llm", "api_key")):
        if patch.get(section, {}).get(key) == "••••••••":
            patch[section].pop(key, None)
    provs = patch.get("llm", {}).get("providers") or {}
    for p, v in list(provs.items()):
        if isinstance(v, dict) and v.get("api_key") == "••••••••":
            v.pop("api_key")
    new = config.patch_settings(patch)
    return {"ok": True, "settings": config.redact(new)}


def do_backtest(body: dict) -> dict:
    if not LINK.connected:
        st = LINK.connect()
        if not st.get("connected"):
            return {"ok": False, "error": f"MT5 not connected: {st.get('error')}"}
    symbol = (body.get("symbol") or "EURUSD").upper()
    ltf = (body.get("ltf") or "M1").upper()
    htf = (body.get("htf") or "M15").upper()
    candles = int(body.get("candles") or 1500)
    engines = body.get("engines") or None
    rules = body.get("rules") or {}
    if body.get("strategy_text"):
        rules = {**strategies.parse_strategy_text(body["strategy_text"]), **rules}
    res = bt.run(symbol, ltf=ltf, htf=htf, candles=candles,
                 engines=engines, rules=rules,
                 min_confidence=float(body.get("min_confidence") or 60),
                 tp_rr=float(body.get("tp_rr") or 2.0),
                 risk_pct=float(body.get("risk_pct") or 1.0),
                 start_equity=float(body.get("start_equity") or 10000))
    if res.get("ok"):
        try:
            fn = os.path.join(config.BACKTEST_DIR, f"{symbol}_{ltf}_{int(time.time())}.json")
            with open(fn, "w", encoding="utf-8") as fh:
                json.dump(res, fh, default=str)
            res["saved"] = fn
        except Exception:
            pass
        STORE.emit("analysis", f"Backtest {symbol} {ltf}/{htf}: {res['trades']} trades · "
                               f"WR {res['win_rate']}% · PF {res['profit_factor']} · "
                               f"{res['return_pct']:+.1f}% · DD {res['max_drawdown_pct']}%",
                   "analyst", "success" if res["net_pnl"] > 0 else "info")
    return res


def do_strategy_parse(body: dict) -> dict:
    text = body.get("text") or ""
    rules = strategies.parse_strategy_text(text)
    out = {"ok": True, "rules": rules, "summary": strategies.rules_summary(rules), "llm": None}
    used_llm = False
    s = config.settings()
    if body.get("use_llm") and llm.is_enabled(s):
        prompt = (
            "Convert this trading strategy into a compact JSON rule set with any of these keys: "
            '{"engines":["trend_pullback|breakout_retest|liquidity_sweep|orderblock_fvg|ema_stack_momentum|mean_reversion_bb"],'
            '"side":"BUY|SELL","min_rr":number,"min_confidence":number,"min_adx":number,"rsi_buy":number,"rsi_sell":number,'
            '"max_sl_atr":number,"risk_pct":number,"trend_follow_only":boolean}. Reply with JSON only.\n'
            f"STRATEGY: {text}"
        )
        r = llm.chat(s, [{"role": "user", "content": prompt}], max_tokens=300, temperature=0.1)
        if r.get("ok"):
            parsed = llm.parse_json_block(r.get("text", ""))
            if parsed:
                merged = dict(rules)
                for k, v in parsed.items():
                    if v not in (None, "", [], {}):
                        merged[k] = v
                rules = merged
                out["rules"] = rules
                out["summary"] = strategies.rules_summary(rules)
                out["llm"] = {"provider": r.get("provider"), "model": r.get("model")}
                used_llm = True
        else:
            out["llm_error"] = r.get("error")
    config.patch_settings({"strategy": {"custom_text": text, "custom_rules": rules}})
    STORE.emit("analysis", f"Strategy parsed: {strategies.rules_summary(rules)}"
                           + (" (LLM-assisted)" if used_llm else ""), "analyst", "info",
               {"rules": rules})
    return out


def do_close(body: dict) -> dict:
    pid = body.get("id")
    try:
        if pid is None:
            r = LINK.close_all()
        else:
            r = LINK.close_position(int(pid))
        STORE.emit("order", f"Close requested for position {pid or 'ALL'}", "supervisor", "info")
        return {"ok": True, "result": r}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


# ---------------------------------------------------------------------------
# HTTP handler
# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "AYTalgo/1.0"

    def log_message(self, fmt, *args):  # keep stdout clean
        try:
            with open(os.path.join(config.LOG_DIR, "http.log"), "a", encoding="utf-8") as fh:
                fh.write("%s %s\n" % (time.strftime("%H:%M:%S"), fmt % args))
        except Exception:
            pass

    # ---- helpers ---------------------------------------------------------
    def _send(self, code: int, body: bytes, ctype: str = "application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _json(self, obj, code: int = 200):
        self._send(code, json.dumps(obj, default=str).encode("utf-8"))

    def _body(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0:
                return {}
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    def _static(self, path: str):
        rel = path.lstrip("/") or "index.html"
        fn = os.path.normpath(os.path.join(config.WEB_DIR, rel))
        if not fn.startswith(config.WEB_DIR) or not os.path.exists(fn) or os.path.isdir(fn):
            fn = os.path.join(config.WEB_DIR, "index.html")
            if not os.path.exists(fn):
                return self._send(404, b"dashboard files missing", "text/plain")
        ctype = mimetypes.guess_type(fn)[0] or "application/octet-stream"
        with open(fn, "rb") as fh:
            data = fh.read()
        self._send(200, data, ctype)

    # ---- GET -------------------------------------------------------------
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path, qs = parsed.path, urllib.parse.parse_qs(parsed.query)
        try:
            if path == "/api/state":
                return self._json(snapshot_state())
            if path == "/api/stream":
                return self._sse()
            if path == "/api/candles":
                sym = (qs.get("symbol") or ["EURUSD"])[0].upper()
                tf = (qs.get("tf") or ["M15"])[0].upper()
                n = int((qs.get("count") or ["180"])[0])
                if not LINK.connected:
                    return self._json({"ok": False, "error": "not connected"})
                c = FEED.candles(sym, tf, n)
                return self._json({"ok": True, "symbol": sym, "tf": tf, "candles": c})
            if path == "/api/quote":
                sym = (qs.get("symbol") or ["EURUSD"])[0].upper()
                return self._json({"ok": True, "symbol": sym, "quote": FEED.price(sym) if LINK.connected else {}})
            if path == "/api/llm/providers":
                return self._json({"ok": True, "providers": llm.provider_meta()})
            if path == "/api/journal":
                return self._json({"ok": True, "journal": config.read_journal(200)})
            if path == "/api/health":
                return self._json({"ok": True, "uptime": round(time.time() - START_TS, 1),
                                   "connected": LINK.connected, "mode": LINK.mode})
            if path.startswith("/api/"):
                return self._json({"ok": False, "error": "unknown endpoint"}, 404)
            return self._static(path)
        except MT5Error as exc:
            return self._json({"ok": False, "error": str(exc)}, 200)
        except Exception as exc:
            return self._json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 200)

    def _sse(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        q = STORE.subscribe()
        last_state = 0.0
        try:
            self.wfile.write(b"retry: 2000\n\n")
            self.wfile.flush()
            while True:
                try:
                    ev = q.get(timeout=0.5)
                    self.wfile.write(b"event: activity\ndata: " + json.dumps(ev, default=str).encode() + b"\n\n")
                    self.wfile.flush()
                except queue.Empty:
                    pass
                now = time.time()
                if now - last_state >= 1.5:
                    last_state = now
                    payload = json.dumps(snapshot_state(light=True), default=str).encode()
                    self.wfile.write(b"event: state\ndata: " + payload + b"\n\n")
                    self.wfile.flush()
        except Exception:
            pass
        finally:
            STORE.unsubscribe(q)

    # ---- POST ------------------------------------------------------------
    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        body = self._body()
        try:
            if path == "/api/connect":
                return self._json(do_connect(body))
            if path == "/api/disconnect":
                LINK.disconnect()
                config.patch_settings({"mt5": {"connected": False}})
                STORE.emit("system", "MT5 disconnected", "engine", "warn")
                return self._json({"ok": True, "link": LINK.status()})
            if path == "/api/settings":
                return self._json(do_settings(body))
            if path == "/api/engine/start":
                return self._json(ENGINE.start(body.get("mode") or "auto"))
            if path == "/api/engine/stop":
                return self._json(ENGINE.stop())
            if path == "/api/engine/scan":
                return self._json(ENGINE.scan_once(body.get("mode") or ENGINE.mode or "auto"))
            if path == "/api/engine/approve":
                return self._json(ENGINE.approve(int(body.get("index", -1))))
            if path == "/api/engine/reject":
                return self._json(ENGINE.reject(int(body.get("index", -1))))
            if path == "/api/backtest":
                return self._json(do_backtest(body))
            if path == "/api/strategy/parse":
                return self._json(do_strategy_parse(body))
            if path == "/api/llm/test":
                return self._json(llm.test_connection(body.get("provider", "openai"),
                                                      body.get("api_key", ""), body.get("model", ""),
                                                      body.get("base_url", ""),
                                                      int(body.get("timeout", 30))))
            if path == "/api/llm/models":
                return self._json(llm.list_models(body.get("provider", "openai"),
                                                  body.get("api_key", ""), body.get("base_url", "")))
            if path == "/api/close":
                return self._json(do_close(body))
            if path == "/api/watchlist/add":
                sym = (body.get("symbol") or "").upper().strip()
                if not sym:
                    return self._json({"ok": False, "error": "symbol required"})
                wl = list(config.settings().get("market", {}).get("watchlist") or [])
                if sym not in wl:
                    wl.append(sym)
                    config.patch_settings({"market": {"watchlist": wl}})
                return self._json({"ok": True, "watchlist": wl})
            if path == "/api/watchlist/remove":
                sym = (body.get("symbol") or "").upper().strip()
                wl = [w for w in (config.settings().get("market", {}).get("watchlist") or []) if w.upper() != sym]
                config.patch_settings({"market": {"watchlist": wl}})
                return self._json({"ok": True, "watchlist": wl})
            if path == "/api/symbols":
                if not LINK.connected:
                    return self._json({"ok": False, "error": "not connected", "symbols": []})
                return self._json({"ok": True, "symbols": LINK.symbols(body.get("group") or None)[:500]})
            return self._json({"ok": False, "error": "unknown endpoint"}, 404)
        except MT5Error as exc:
            return self._json({"ok": False, "error": str(exc)})
        except Exception as exc:
            return self._json({"ok": False, "error": f"{type(exc).__name__}: {exc}"})


def serve(port: int = 8765, host: str = "127.0.0.1"):
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    return httpd
