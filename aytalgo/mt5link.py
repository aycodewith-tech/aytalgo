"""
MT5Link — one unified async-free interface to MetaTrader 5 with three backends:

    mcp     : speaks MCP JSON-RPC over stdio to `metatrader-mcp-server`
              (the exact server from ariadng/metatrader-mcp-server, 25 tools)
    direct  : imports the MetaTrader5 python package in-process (Windows native)
    sim     : built-in synthetic broker (offline demo / paper sandbox)

Everything the agents need goes through MT5Link, so swapping a backend never
touches agent code.

Wire facts learned from the server source (see README "Research notes"):
  * timeframes are "M1" .. "MN1" (case-insensitive)
  * get_candles_latest returns CSV, newest candle FIRST
  * place_market_order takes ONLY (symbol, volume, type) -> attach SL/TP with a
    follow-up modify_position(id, stop_loss, take_profit)
  * place_pending_order takes stop_loss / take_profit directly
"""
from __future__ import annotations

import csv
import io
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time

from . import config


class MT5Error(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _to_float(x, default=0.0):
    try:
        if x in ("", None, "None", "nan"):
            return default
        return float(x)
    except (TypeError, ValueError):
        return default


def parse_csv(text: str) -> list[dict]:
    """Parse an MCP CSV payload (pandas df.to_csv) into typed dicts."""
    if not text or not text.strip():
        return []
    reader = csv.DictReader(io.StringIO(text))
    rows = []
    for raw in reader:
        row = {}
        for k, v in raw.items():
            if k is None:
                continue
            key = k.strip()
            if key == "":
                continue
            if isinstance(v, str):
                v = v.strip()
            if key in ("time", "symbol", "comment", "type", "status"):
                row[key] = v
            else:
                f = _to_float(v, None)
                row[key] = f if f is not None else v
        if row:
            rows.append(row)
    return rows


def parse_payload(text: str):
    """Payloads from FastMCP are either JSON or CSV/plain text. Return python."""
    if text is None:
        return None
    t = text.strip()
    if not t:
        return None
    if t[0] in "{[":
        try:
            return json.loads(t)
        except Exception:
            pass
    # pandas csv?
    first = t.splitlines()[0]
    if first.startswith(",") or ("," in first and ("time" in first or "ticket" in first or "volume" in first)):
        try:
            return parse_csv(t)
        except Exception:
            pass
    return t


# ---------------------------------------------------------------------------
# MCP stdio JSON-RPC client
# ---------------------------------------------------------------------------
class MCPStdioClient:
    def __init__(self, cmd: list[str], env: dict | None = None, name: str = "aytalgo"):
        self.cmd = list(cmd)
        self.env = env
        self.name = name
        self.proc = None
        self._id = 0
        self._lock = threading.RLock()
        self.stderr = []
        self.noise = []
        self.server_info = {}

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> None:
        if self.proc and self.proc.poll() is None:
            return
        self.proc = subprocess.Popen(
            self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, env=self.env, text=True, bufsize=1,
        )
        threading.Thread(target=self._drain_stderr, daemon=True).start()
        r = self._rpc("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": self.name, "version": config.VERSION},
        }, timeout=180)
        self.server_info = (r or {}).get("serverInfo", {})
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})

    def _drain_stderr(self) -> None:
        try:
            for line in self.proc.stderr:
                self.stderr.append(line.rstrip())
                if len(self.stderr) > 400:
                    del self.stderr[:200]
        except Exception:
            pass

    def close(self) -> None:
        try:
            if self.proc and self.proc.stdin:
                self.proc.stdin.close()
        except Exception:
            pass
        try:
            if self.proc:
                self.proc.terminate()
                self.proc.wait(timeout=10)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass
        self.proc = None

    # -- transport ---------------------------------------------------------
    def _send(self, obj: dict) -> None:
        self.proc.stdin.write(json.dumps(obj) + "\n")
        self.proc.stdin.flush()

    def _rpc(self, method: str, params: dict, timeout: int = 120) -> dict:
        with self._lock:
            if not self.proc or self.proc.poll() is not None:
                raise MT5Error("MCP server process is not running")
            self._id += 1
            rid = self._id
            self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            box: dict = {}

            def _reader():
                while True:
                    line = self.proc.stdout.readline()
                    if not line:
                        box["eof"] = True
                        return
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except json.JSONDecodeError:
                        self.noise.append(line)
                        continue
                    if msg.get("id") == rid:
                        box["msg"] = msg
                        return

            t = threading.Thread(target=_reader, daemon=True)
            t.start()
            t.join(timeout)
            if t.is_alive():
                raise MT5Error(f"MCP timeout after {timeout}s on {method}")
            if "msg" not in box:
                raise MT5Error("MCP transport closed (EOF) — " + " | ".join(self.stderr[-4:]))
            msg = box["msg"]
            if "error" in msg:
                raise MT5Error(str(msg["error"].get("message", msg["error"])))
            return msg.get("result", {})

    def tools(self) -> list[dict]:
        return self._rpc("tools/list", {}, timeout=60).get("tools", [])

    def call(self, tool: str, arguments: dict | None = None, timeout: int = 120) -> str:
        res = self._rpc("tools/call", {"name": tool, "arguments": arguments or {}}, timeout=timeout)
        text = "\n".join(c.get("text", "") for c in res.get("content", []) if isinstance(c, dict))
        if res.get("isError"):
            raise MT5Error(f"{tool}: {text.strip()[:400] or 'tool error'}")
        return text


# ---------------------------------------------------------------------------
# synthetic broker (offline demo / paper sandbox)
# ---------------------------------------------------------------------------
SIM_SPECS = {
    # symbol: (price, annual_drift, daily_vol, digits, pip, contract)
    "EURUSD": (1.0725, 0.00, 0.0045, 5, 0.0001, 100000),
    "GBPUSD": (1.2650, 0.0001, 0.0055, 5, 0.0001, 100000),
    "USDJPY": (149.50, 0.02, 0.0050, 3, 0.01, 100000),
    "AUDUSD": (0.6580, 0.00, 0.0058, 5, 0.0001, 100000),
    "USDCAD": (1.3620, 0.00, 0.0040, 5, 0.0001, 100000),
    "USDCHF": (0.8820, 0.00, 0.0040, 5, 0.0001, 100000),
    "NZDUSD": (0.6120, 0.00, 0.0052, 5, 0.0001, 100000),
    "EURJPY": (160.30, 0.02, 0.0050, 3, 0.01, 100000),
    "GBPJPY": (189.10, 0.02, 0.0060, 3, 0.01, 100000),
    "XAUUSD": (4310.0, 0.05, 0.0100, 2, 0.10, 100),
    "XAGUSD": (58.0, 0.03, 0.0140, 3, 0.001, 5000),
    "BTCUSD": (45900.0, 0.10, 0.0300, 2, 1.0, 1),
    "ETHUSD": (3200.0, 0.08, 0.0350, 2, 0.1, 1),
    "US30": (43500.0, 0.06, 0.0080, 2, 1.0, 1),
    "NAS100": (20100.0, 0.08, 0.0110, 2, 1.0, 1),
}

TF_SECONDS = {"M1": 60, "M2": 120, "M3": 180, "M5": 300, "M10": 600, "M15": 900,
              "M20": 1200, "M30": 1800, "H1": 3600, "H2": 7200, "H3": 10800,
              "H4": 14400, "H6": 21600, "H8": 28800, "H12": 43200, "D1": 86400,
              "W1": 604800, "MN1": 2592000}


class SimBroker:
    """Deterministic synthetic market + paper account. No network, no MT5."""

    def __init__(self, seed: int = 7):
        self.rng = random.Random(seed)
        self.balance = 10000.0
        self.currency = "USD"
        self.leverage = 1000
        self.login = "SIM-10001"
        self.server = "AYTalgo-Sim"
        self.positions: dict[int, dict] = {}
        self.pending: dict[int, dict] = {}
        self.deals: list[dict] = []
        self._next_id = 500001
        self._px: dict[str, float] = {}
        self._last_t: dict[str, float] = {}
        self._paths: dict[str, list[float]] = {}
        self._lock = threading.RLock()
        self._spread_mult = {"XAUUSD": 2.0, "BTCUSD": 3.0, "XAGUSD": 2.5}

    # ---- price engine ----------------------------------------------------
    def _spec(self, symbol: str):
        if symbol in SIM_SPECS:
            return SIM_SPECS[symbol]
        base = 100.0 + (abs(hash(symbol)) % 400)
        return (base, 0.02, 0.0120, 2, 0.01, 1)

    def _base(self, symbol: str) -> float:
        return self._spec(symbol)[0]

    def price(self, symbol: str) -> dict:
        with self._lock:
            base, drift, vol, digits, pip, _contract = self._spec(symbol)
            now = time.time()
            if symbol not in self._px:
                # seed path from history so charts are consistent
                self._px[symbol] = base
                self._last_t[symbol] = now
                self._paths[symbol] = [base]
            dt = max(0.0, min(now - self._last_t[symbol], 5.0))
            self._last_t[symbol] = now
            sigma = vol / math.sqrt(86400.0)
            p = self._px[symbol]
            shock = self.rng.gauss(0, 1) * sigma * math.sqrt(max(dt, 1e-3))
            # gentle mean reversion around base so the sim never runs away
            pull = 0.02 * (base - p) / base
            p = p * (1.0 + shock + pull)
            self._px[symbol] = p
            self._paths[symbol].append(p)
            if len(self._paths[symbol]) > 20000:
                del self._paths[symbol][:5000]
            spread = pip * self._spread_mult.get(symbol, 1.0) * max(1.0, p / base) * 2
            r = lambda v: round(v, digits)
            return {"bid": r(p - spread / 2), "ask": r(p + spread / 2), "last": r(p),
                    "volume": self.rng.randint(1, 400), "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}

    def candles(self, symbol: str, timeframe: str, count: int = 200) -> list[dict]:
        """Synthesize OHLCV bars ending at the current sim price."""
        tf = timeframe.upper()
        sec = TF_SECONDS.get(tf, 60)
        base, drift, vol, digits, _pip, _c = self._spec(symbol)
        rng = random.Random(hash((symbol, tf)) & 0xFFFFFFFF)
        now = time.time()
        start = (now // sec) * sec - sec * count
        price = base
        bars = []
        per_bar = vol / math.sqrt(86400.0 / sec)
        trend = 0.0
        for i in range(count):
            if i % 40 == 0:
                trend = rng.choice([-1, -1, 0, 1, 1, 1]) * per_bar * 0.35
            o = price
            drift_bar = trend + rng.gauss(0, per_bar)
            c = o * (1.0 + drift_bar)
            hi = max(o, c) * (1.0 + abs(rng.gauss(0, per_bar * 0.6)))
            lo = min(o, c) * (1.0 - abs(rng.gauss(0, per_bar * 0.6)))
            bars.append({
                "time": time.strftime("%Y-%m-%d %H:%M:%S+00:00", time.gmtime(start + i * sec)),
                "open": round(o, digits), "high": round(hi, digits),
                "low": round(lo, digits), "close": round(c, digits),
                "tick_volume": rng.randint(40, 900), "spread": rng.randint(1, 25), "real_volume": 0,
            })
            price = c
        # pin the last close to the live sim price
        live = self._px.get(symbol) or base
        scale = live / bars[-1]["close"] if bars[-1]["close"] else 1.0
        for b in bars:
            for k in ("open", "high", "low", "close"):
                b[k] = round(b[k] * scale, digits)
        return bars

    # ---- account ---------------------------------------------------------
    def account(self) -> dict:
        bal, fl = self.balance, 0.0
        for p in self.positions.values():
            fl += self._float_pnl(p)
        equity = bal + fl
        margin = sum(self._margin(p) for p in self.positions.values())
        return {
            "balance": round(bal, 2), "equity": round(equity, 2), "profit": round(fl, 2),
            "margin": round(margin, 2), "free_margin": round(equity - margin, 2),
            "margin_level": round(100.0 * equity / margin, 2) if margin else 0.0,
            "leverage": self.leverage, "currency": self.currency, "account_type": "demo",
            "login": self.login, "server": self.server,
        }

    def _value_per_price_unit(self, symbol: str) -> float:
        return float(self._spec(symbol)[5])

    def _float_pnl(self, p: dict) -> float:
        px = self.price(p["symbol"])
        cur = px["bid"] if p["type"] == "BUY" else px["ask"]
        d = (cur - p["price_open"]) if p["type"] == "BUY" else (p["price_open"] - cur)
        return d * self._value_per_price_unit(p["symbol"]) * p["volume"]

    def _margin(self, p: dict) -> float:
        return p["price_open"] * self._value_per_price_unit(p["symbol"]) * p["volume"] / max(1, self.leverage)

    # ---- orders ----------------------------------------------------------
    def _fill(self, symbol: str, side: str, volume: float) -> dict:
        px = self.price(symbol)
        price = px["ask"] if side == "BUY" else px["bid"]
        self._next_id += 1
        pid = self._next_id
        pos = {"ticket": pid, "id": pid, "symbol": symbol, "type": side, "volume": volume,
               "price_open": price, "sl": 0.0, "tp": 0.0, "profit": 0.0,
               "time": time.strftime("%Y-%m-%d %H:%M:%S"), "comment": "aytalgo-sim"}
        self.positions[pid] = pos
        return pos

    def place_market_order(self, symbol: str, volume: float, type: str) -> dict:
        with self._lock:
            volume = round(float(volume), 2)
            if volume <= 0:
                return {"error": True, "message": "volume must be > 0"}
            pos = self._fill(symbol, type.upper(), volume)
            self.deals.append({"ticket": pos["ticket"], "symbol": symbol, "type": type.upper(),
                               "volume": volume, "price": pos["price_open"], "profit": 0.0,
                               "time": pos["time"], "entry": "in"})
            return {"error": False, "message": f"{type.upper()} {symbol} {volume} LOT at {pos['price_open']} success (Position ID: {pos['ticket']})",
                    "data": {"order": pos["ticket"], "price": pos["price_open"], "volume": volume}}

    def modify_position(self, id, stop_loss=None, take_profit=None) -> dict:
        with self._lock:
            p = self.positions.get(int(id))
            if not p:
                return {"error": True, "message": f"position {id} not found"}
            if stop_loss is not None:
                p["sl"] = float(stop_loss)
            if take_profit is not None:
                p["tp"] = float(take_profit)
            return {"error": False, "message": f"position {id} modified sl={p['sl']} tp={p['tp']}"}

    def close_position(self, id) -> dict:
        with self._lock:
            p = self.positions.pop(int(id), None)
            if not p:
                return {"error": True, "message": f"position {id} not found"}
            pnl = self._float_pnl(p)
            self.balance += pnl
            self.deals.append({"ticket": p["ticket"], "symbol": p["symbol"], "type": p["type"],
                               "volume": p["volume"], "price": self.price(p["symbol"])["bid"],
                               "profit": round(pnl, 2), "time": time.strftime("%Y-%m-%d %H:%M:%S"), "entry": "out"})
            return {"error": False, "message": f"position {id} closed pnl={pnl:.2f}", "data": {"profit": round(pnl, 2)}}

    def close_all(self) -> dict:
        out = []
        for pid in list(self.positions):
            out.append(self.close_position(pid))
        return {"error": False, "message": f"closed {len(out)} positions"}

    def positions_list(self) -> list[dict]:
        with self._lock:
            for p in self.positions.values():
                p["profit"] = round(self._float_pnl(p), 2)
            return list(self.positions.values())

    def manage_tick(self) -> None:
        """Hit SL/TP + intrabar sanity for the sim broker."""
        with self._lock:
            for pid, p in list(self.positions.items()):
                px = self.price(p["symbol"])
                hi, lo = max(px["bid"], px["ask"]), min(px["bid"], px["ask"])
                if p["type"] == "BUY":
                    if p["sl"] and lo <= p["sl"]:
                        self.close_position(pid)
                    elif p["tp"] and hi >= p["tp"]:
                        self.close_position(pid)
                else:
                    if p["sl"] and hi >= p["sl"]:
                        self.close_position(pid)
                    elif p["tp"] and lo <= p["tp"]:
                        self.close_position(pid)


# ---------------------------------------------------------------------------
# MT5Link
# ---------------------------------------------------------------------------
class MT5Link:
    def __init__(self):
        self.mode = "disconnected"
        self.client: MCPStdioClient | None = None
        self.sim: SimBroker | None = None
        self.mt5 = None
        self.direct = None
        self._lock = threading.RLock()
        self._cred_path = ""
        self._last_error = ""
        self.connected_at = 0.0
        self.server_info = {}

    # ------------------------------------------------------------------ state
    @property
    def connected(self) -> bool:
        if self.mode == "mcp":
            return bool(self.client and self.client.proc and self.client.proc.poll() is None)
        if self.mode == "direct":
            return bool(self.mt5 is not None)
        if self.mode == "sim":
            return True
        return False

    def status(self) -> dict:
        return {
            "mode": self.mode, "connected": self.connected,
            "error": self._last_error, "connected_at": self.connected_at,
            "server_info": self.server_info, "cred_file": self._cred_path,
        }

    # ------------------------------------------------------------------ connect
    def _build_mcp_cmd(self, cfg: dict) -> tuple[list[str], dict]:
        env = dict(os.environ)
        login = cfg.get("login") or ""
        password = cfg.get("password") or ""
        server = cfg.get("server") or ""
        explicit = (cfg.get("mcp_command") or "").strip()
        if explicit:
            return explicit.split(), env
        # Prefer the ARIA Wine launcher if present (macOS)
        launcher = ""
        for cand in config.MCP_LAUNCHER_CANDIDATES:
            if os.path.exists(cand):
                launcher = cand
                break
        if launcher and sys.platform == "darwin":
            if login and password and server:
                self._cred_path = config.write_cred_file(login, password, server)
                env["MT5_CRED_FILE"] = self._cred_path
            return ["/bin/bash", launcher], env
        # Standard PyPI entry point (Windows / Linux with MT5)
        exe = shutil.which("metatrader-mcp-server")
        cmd = [exe] if exe else ["metatrader-mcp-server"]
        if login:
            cmd += ["--login", str(login), "--password", str(password), "--server", str(server)]
        cmd += ["--transport", "stdio"]
        if cfg.get("terminal_path"):
            cmd += ["--path", cfg["terminal_path"]]
        return cmd, env

    def connect(self, cfg: dict | None = None, mode: str | None = None, force: bool = False) -> dict:
        """(Re)connect using the saved settings. Returns status()."""
        with self._lock:
            cfg = cfg or config.settings().get("mt5", {})
            want = (mode or cfg.get("mode") or "auto").lower()
            if self.connected and not force and self.mode != "disconnected":
                return self.status()
            self.disconnect()
            self._last_error = ""

            order = ["mcp", "direct", "sim"] if want == "auto" else [want]
            errors = []
            for candidate in order:
                try:
                    if candidate == "mcp":
                        cmd, env = self._build_mcp_cmd(cfg)
                        c = MCPStdioClient(cmd, env)
                        c.start()
                        self.client = c
                        self.mode = "mcp"
                        self.server_info = c.server_info
                    elif candidate == "direct":
                        import MetaTrader5 as mt5  # type: ignore
                        ok = mt5.initialize(
                            login=int(cfg.get("login") or 0) or None,
                            password=cfg.get("password") or None,
                            server=cfg.get("server") or None,
                            path=cfg.get("terminal_path") or None,
                        )
                        if not ok:
                            raise MT5Error(f"mt5.initialize failed: {mt5.last_error()}")
                        self.mt5 = mt5
                        self.mode = "direct"
                        self.server_info = {"name": "MetaTrader5", "version": str(mt5.version())}
                    elif candidate == "sim":
                        self.sim = SimBroker()
                        self.mode = "sim"
                        self.server_info = {"name": "AYTalgo-Sim", "version": config.VERSION}
                    # smoke test
                    acc = self.account()
                    if not acc or "balance" not in acc:
                        raise MT5Error("account probe returned no balance")
                    self.connected_at = time.time()
                    self._last_error = ""
                    return self.status()
                except Exception as exc:  # try next backend
                    errors.append(f"{candidate}: {exc}")
                    self.disconnect()
            self._last_error = " | ".join(errors) or "no backend available"
            return self.status()

    def disconnect(self) -> None:
        try:
            if self.client:
                self.client.close()
        except Exception:
            pass
        try:
            if self.mt5 is not None:
                self.mt5.shutdown()
        except Exception:
            pass
        self.client = None
        self.mt5 = None
        self.sim = None
        self.mode = "disconnected"

    # ------------------------------------------------------------------ dispatch
    def _mcp(self, tool: str, args: dict, timeout: int = 120):
        with self._lock:
            if not self.client or self.mode != "mcp":
                raise MT5Error("not connected via MCP")
            text = self.client.call(tool, args, timeout=timeout)
        return parse_payload(text)

    def call(self, tool: str, timeout: int = 120, **args):
        """Call an MCP tool name against whatever backend is active."""
        if self.mode == "mcp":
            return self._mcp(tool, args, timeout=timeout)
        if self.mode == "sim":
            return self._sim_call(tool, args)
        if self.mode == "direct":
            return self._direct_call(tool, args)
        raise MT5Error("MT5Link is not connected")

    # ---------------------------------------------------------- sim adapter
    def _sim_call(self, tool: str, args: dict):
        s = self.sim
        if tool == "get_account_info":
            return s.account()
        if tool == "get_symbol_price":
            return s.price(args["symbol_name"])
        if tool == "get_candles_latest":
            return s.candles(args["symbol_name"], args.get("timeframe", "M15"), int(args.get("count", 100)))
        if tool == "get_all_symbols":
            return list(SIM_SPECS.keys())
        if tool == "get_symbols":
            g = (args.get("group") or "").replace("*", "").upper()
            return [x for x in SIM_SPECS if g in x.upper()]
        if tool == "get_all_positions":
            return s.positions_list()
        if tool == "get_all_pending_orders":
            return list(s.pending.values())
        if tool == "place_market_order":
            return s.place_market_order(args["symbol"], float(args["volume"]), args["type"])
        if tool == "modify_position":
            return s.modify_position(args["id"], args.get("stop_loss"), args.get("take_profit"))
        if tool == "close_position":
            return s.close_position(args["id"])
        if tool in ("close_all_positions", "close_all_profitable_positions", "close_all_losing_positions"):
            return s.close_all()
        if tool == "place_pending_order":
            return {"error": True, "message": "pending orders are not simulated in sim mode"}
        if tool in ("get_deals", "get_orders"):
            return list(s.deals)
        return {"error": True, "message": f"sim: unsupported tool {tool}"}

    # ------------------------------------------------------- direct adapter
    def _direct_call(self, tool: str, args: dict):
        mt5 = self.mt5
        if tool == "get_account_info":
            a = mt5.account_info()
            if a is None:
                raise MT5Error("account_info() is None")
            d = a._asdict()
            return {
                "balance": d.get("balance"), "equity": d.get("equity"), "profit": d.get("profit"),
                "margin": d.get("margin"), "free_margin": d.get("margin_free"),
                "margin_level": d.get("margin_level"), "leverage": d.get("leverage"),
                "currency": d.get("currency"), "login": d.get("login"), "server": d.get("server"),
                "account_type": "demo" if d.get("trade_mode") == 0 else "real",
            }
        if tool == "get_symbol_price":
            t = mt5.symbol_info_tick(args["symbol_name"])
            if t is None:
                raise MT5Error(f"no tick for {args['symbol_name']}")
            return {"bid": t.bid, "ask": t.ask, "last": t.last, "volume": t.volume,
                    "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t.time))}
        if tool == "get_candles_latest":
            tf = getattr(mt5, "TIMEFRAME_" + args.get("timeframe", "M15").upper(), mt5.TIMEFRAME_M15)
            rates = mt5.copy_rates_from_pos(args["symbol_name"], tf, 0, int(args.get("count", 100)))
            if rates is None:
                raise MT5Error(f"no candles for {args['symbol_name']}")
            out = []
            for r in rates:
                out.append({"time": time.strftime("%Y-%m-%d %H:%M:%S+00:00", time.gmtime(int(r["time"]))),
                            "open": float(r["open"]), "high": float(r["high"]), "low": float(r["low"]),
                            "close": float(r["close"]), "tick_volume": int(r["tick_volume"]),
                            "spread": int(r["spread"]), "real_volume": int(r["real_volume"])})
            out.reverse()
            return out
        if tool == "get_all_symbols":
            return [s.name for s in (mt5.symbols_get() or [])]
        if tool == "get_symbols":
            return [s.name for s in (mt5.symbols_get(args.get("group") or "*") or [])]
        if tool == "get_all_positions":
            return [p._asdict() for p in (mt5.positions_get() or [])]
        if tool == "get_all_pending_orders":
            return [o._asdict() for o in (mt5.orders_get() or [])]
        if tool == "place_market_order":
            sym = args["symbol"]
            mt5.symbol_select(sym, True)
            t = mt5.symbol_info_tick(sym)
            side = args["type"].upper()
            price = t.ask if side == "BUY" else t.bid
            req = {"action": mt5.TRADE_ACTION_DEAL, "symbol": sym, "volume": float(args["volume"]),
                   "type": mt5.ORDER_TYPE_BUY if side == "BUY" else mt5.ORDER_TYPE_SELL,
                   "price": price, "deviation": 20, "magic": 770077, "comment": "aytalgo",
                   "type_time": mt5.ORDER_TIME_GTC, "type_filling": mt5.ORDER_FILLING_IOC}
            r = mt5.order_send(req)
            if r is None or r.retcode != mt5.TRADE_RETCODE_DONE:
                return {"error": True, "message": f"order_send failed retcode={getattr(r, 'retcode', None)} {getattr(r, 'comment', '')}"}
            return {"error": False, "message": f"{side} {sym} {args['volume']} success (Position ID: {r.order})",
                    "data": {"order": r.order, "price": r.price, "volume": r.volume}}
        if tool == "place_pending_order":
            sym = args["symbol"]
            mt5.symbol_select(sym, True)
            t = mt5.symbol_info_tick(sym)
            side = args["type"].upper()
            price = float(args["price"])
            if side == "BUY":
                otype = mt5.ORDER_TYPE_BUY_LIMIT if t.ask > price else mt5.ORDER_TYPE_BUY_STOP
            else:
                otype = mt5.ORDER_TYPE_SELL_LIMIT if t.bid < price else mt5.ORDER_TYPE_SELL_STOP
            req = {"action": mt5.TRADE_ACTION_PENDING, "symbol": sym, "volume": float(args["volume"]),
                   "type": otype, "price": price, "sl": float(args.get("stop_loss") or 0),
                   "tp": float(args.get("take_profit") or 0), "magic": 770077, "comment": "aytalgo",
                   "type_time": mt5.ORDER_TIME_GTC, "type_filling": mt5.ORDER_FILLING_RETURN}
            r = mt5.order_send(req)
            if r is None or r.retcode != mt5.TRADE_RETCODE_DONE:
                return {"error": True, "message": f"pending order failed retcode={getattr(r, 'retcode', None)} {getattr(r, 'comment', '')}"}
            return {"error": False, "message": f"pending {sym} order {r.order} placed", "data": {"order": r.order}}
        if tool == "modify_position":
            pos = mt5.positions_get(ticket=int(args["id"]))
            if not pos:
                return {"error": True, "message": f"position {args['id']} not found"}
            p = pos[0]
            req = {"action": mt5.TRADE_ACTION_SLTP, "position": int(args["id"]), "symbol": p.symbol,
                   "sl": float(args.get("stop_loss") if args.get("stop_loss") is not None else p.sl),
                   "tp": float(args.get("take_profit") if args.get("take_profit") is not None else p.tp)}
            r = mt5.order_send(req)
            ok = r is not None and r.retcode == mt5.TRADE_RETCODE_DONE
            return {"error": not ok, "message": f"modify {args['id']} retcode={getattr(r, 'retcode', None)}"}
        if tool == "close_position":
            pos = mt5.positions_get(ticket=int(args["id"]))
            if not pos:
                return {"error": True, "message": f"position {args['id']} not found"}
            p = pos[0]
            t = mt5.symbol_info_tick(p.symbol)
            req = {"action": mt5.TRADE_ACTION_DEAL, "position": int(args["id"]), "symbol": p.symbol,
                   "volume": p.volume, "deviation": 20, "magic": 770077, "comment": "aytalgo-close",
                   "type": mt5.ORDER_TYPE_SELL if p.type == 0 else mt5.ORDER_TYPE_BUY,
                   "price": t.bid if p.type == 0 else t.ask,
                   "type_time": mt5.ORDER_TIME_GTC, "type_filling": mt5.ORDER_FILLING_IOC}
            r = mt5.order_send(req)
            ok = r is not None and r.retcode == mt5.TRADE_RETCODE_DONE
            return {"error": not ok, "message": f"close {args['id']} retcode={getattr(r, 'retcode', None)}",
                    "data": {"profit": getattr(r, "profit", 0.0)}}
        if tool in ("close_all_positions", "close_all_profitable_positions", "close_all_losing_positions"):
            out = []
            for p in (mt5.positions_get() or []):
                if tool == "close_all_profitable_positions" and p.profit <= 0:
                    continue
                if tool == "close_all_losing_positions" and p.profit > 0:
                    continue
                out.append(self._direct_call("close_position", {"id": p.ticket}))
            return {"error": False, "message": f"closed {len(out)} positions"}
        if tool in ("cancel_all_pending_orders", "get_deals", "get_orders"):
            if tool == "cancel_all_pending_orders":
                for o in (mt5.orders_get() or []):
                    mt5.order_send({"action": mt5.TRADE_ACTION_REMOVE, "order": o.ticket})
                return {"error": False, "message": "pending orders cancelled"}
            if tool == "get_deals":
                frm = args.get("from_date"); to = args.get("to_date")
                d0 = time.mktime(time.strptime(frm, "%Y-%m-%d")) if frm else time.time() - 30 * 86400
                d1 = time.mktime(time.strptime(to, "%Y-%m-%d")) + 86399 if to else time.time() + 3600
                deals = mt5.history_deals_get(d0, d1) or []
                return [d._asdict() for d in deals]
            if tool == "get_orders":
                return [o._asdict() for o in (mt5.orders_get() or [])]
        raise MT5Error(f"direct: unsupported tool {tool}")

    # ------------------------------------------------------------ typed API
    def account(self) -> dict:
        out = self.call("get_account_info")
        if isinstance(out, dict) and "error" in out and out.get("error"):
            raise MT5Error(out.get("message", "account error"))
        return out if isinstance(out, dict) else {}

    def price(self, symbol: str) -> dict:
        out = self.call("get_symbol_price", symbol_name=symbol)
        return out if isinstance(out, dict) else {}

    def candles(self, symbol: str, timeframe: str = "M15", count: int = 200) -> list[dict]:
        """Return candles ASCENDING by time with numeric fields."""
        out = self.call("get_candles_latest", timeout=180, symbol_name=symbol,
                        timeframe=timeframe.upper(), count=int(count))
        rows = out if isinstance(out, list) else parse_payload(out) or []
        if not isinstance(rows, list):
            rows = []
        clean = []
        for r in rows:
            if not isinstance(r, dict) or "close" not in r:
                continue
            clean.append({
                "time": r.get("time"), "open": _to_float(r.get("open")), "high": _to_float(r.get("high")),
                "low": _to_float(r.get("low")), "close": _to_float(r.get("close")),
                "volume": _to_float(r.get("tick_volume", r.get("volume", 0))),
                "spread": _to_float(r.get("spread", 0)),
            })
        try:
            clean.sort(key=lambda c: str(c["time"]))
        except Exception:
            pass
        return clean

    def symbols(self, group: str | None = None) -> list[str]:
        """Symbol names. MCP returns newline-separated text; direct/sim return lists."""
        out = self.call("get_symbols", group=group) if group else self.call("get_all_symbols")
        if isinstance(out, dict):
            out = out.get("symbols") or out.get("data") or out.get("result") or []
        if isinstance(out, str):
            parts = [x.strip().strip("'\",") for x in out.replace(",", "\n").splitlines()]
            return [x for x in parts if x and not x.startswith("symbol")]
        return [str(s) for s in (out or [])]

    @staticmethod
    def _norm_pos(p: dict) -> dict:
        """Canonical position record across all backends."""
        t = p.get("type")
        if isinstance(t, str) and t.upper() in ("BUY", "SELL"):
            side = t.upper()
        else:
            side = "BUY" if str(t) in ("0", "0.0", "BUY", "buy") else "SELL"
        return {
            "id": int(_to_float(p.get("id", p.get("ticket", 0)))),
            "symbol": p.get("symbol", ""),
            "type": side,
            "volume": _to_float(p.get("volume", 0)),
            "open": _to_float(p.get("open", p.get("price_open", 0))),
            "sl": _to_float(p.get("stop_loss", p.get("sl", 0))),
            "tp": _to_float(p.get("take_profit", p.get("tp", 0))),
            "profit": _to_float(p.get("profit", 0)),
            "swap": _to_float(p.get("swap", 0)),
            "time": str(p.get("time", "")),
            "comment": str(p.get("comment", "")),
        }

    def positions(self) -> list[dict]:
        out = self.call("get_all_positions")
        rows = out if isinstance(out, list) else (parse_payload(out) if isinstance(out, str) else [])
        if not isinstance(rows, list):
            return []
        return [self._norm_pos(p) for p in rows if isinstance(p, dict) and (p.get("symbol") or p.get("ticket"))]

    def pending(self) -> list[dict]:
        out = self.call("get_all_pending_orders")
        rows = out if isinstance(out, list) else (parse_payload(out) if isinstance(out, str) else [])
        if not isinstance(rows, list):
            return []
        return [p for p in rows if isinstance(p, dict) and p.get("symbol")]

    # ------------------------------------------------------------ trading
    def market_order(self, symbol: str, side: str, volume: float,
                     sl: float | None = None, tp: float | None = None) -> dict:
        """Place a market order then attach SL/TP (MCP market orders take no SL/TP)."""
        side = side.upper()
        res = self.call("place_market_order", symbol=symbol, volume=round(float(volume), 2), type=side)
        if not isinstance(res, dict):
            return {"ok": False, "message": f"unexpected response: {str(res)[:200]}"}
        if res.get("error"):
            return {"ok": False, "message": res.get("message", "order error")}
        msg = res.get("message", "")
        pid = None
        m = re.search(r"Position ID:\s*(\d+)", msg)
        if m:
            pid = int(m.group(1))
        elif isinstance(res.get("data"), dict):
            pid = res["data"].get("order") or res["data"].get("ticket")
        out = {"ok": True, "message": msg, "position_id": pid, "sl": sl, "tp": tp}
        if pid and (sl or tp):
            mod = self.call("modify_position", id=int(pid), stop_loss=float(sl or 0.0), take_profit=float(tp or 0.0))
            out["modify"] = mod
            if isinstance(mod, dict) and mod.get("error"):
                out["ok"] = False
                out["message"] = msg + " | SL/TP failed: " + str(mod.get("message"))
        return out

    def pending_order(self, symbol: str, side: str, volume: float, price: float,
                      sl: float | None = None, tp: float | None = None) -> dict:
        res = self.call("place_pending_order", symbol=symbol, volume=round(float(volume), 2),
                        type=side.upper(), price=float(price), stop_loss=float(sl or 0.0),
                        take_profit=float(tp or 0.0))
        if not isinstance(res, dict):
            return {"ok": False, "message": str(res)[:200]}
        if res.get("error"):
            return {"ok": False, "message": res.get("message", "pending error")}
        msg = res.get("message", "")
        oid = None
        m = re.search(r"Order ID:\s*(\d+)", msg)
        if m:
            oid = int(m.group(1))
        return {"ok": True, "message": msg, "order_id": oid}

    def close_position(self, position_id) -> dict:
        return self.call("close_position", id=int(position_id))

    def close_all(self) -> dict:
        return self.call("close_all_positions")


LINK = MT5Link()
