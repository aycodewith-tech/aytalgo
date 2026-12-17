"""Configuration, paths and persistent settings for AYTalgo (stdlib only)."""
from __future__ import annotations

import copy
import json
import os
import stat
import threading
import time

APP_NAME = "AYTalgo"
VERSION = "1.0.0"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.environ.get("AYTALGO_DATA_DIR") or os.path.join(ROOT, "data")
LOG_DIR = os.path.join(ROOT, "logs")
WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
JOURNAL_FILE = os.path.join(DATA_DIR, "journal.jsonl")
TRADES_FILE = os.path.join(DATA_DIR, "trades.json")
AGENT_LOG_FILE = os.path.join(DATA_DIR, "agent_activity.jsonl")
BACKTEST_DIR = os.path.join(DATA_DIR, "backtests")

for _d in (DATA_DIR, LOG_DIR, BACKTEST_DIR):
    os.makedirs(_d, exist_ok=True)

# --- MT5 credential bridge used on macOS/Wine -------------------------------
# The ARIA metatrader MCP launcher reads MT5_LOGIN / MT5_PASSWORD / MT5_SERVER
# from a shell file pointed to by MT5_CRED_FILE.
MCP_LAUNCHER_CANDIDATES = [
    os.path.expanduser("~/.aria/mcp/metatrader-mcp/run-metatrader-mcp.sh"),
    os.path.join(ROOT, "run-metatrader-mcp.sh"),
]

# ---------------------------------------------------------------------------
# Default settings
# ---------------------------------------------------------------------------
DEFAULT_SETTINGS = {
    "mt5": {
        # auto | mcp | direct | sim
        "mode": "auto",
        "login": "",
        "password": "",
        "server": "",
        "terminal_path": "",
        "mcp_command": "",     # optional explicit override, e.g. "metatrader-mcp-server"
        "connected": False,
    },
    "llm": {
        "enabled": False,
        "provider": "none",
        "model": "",
        "api_key": "",
        "base_url": "",
        "temperature": 0.2,
        "max_tokens": 900,
        "timeout": 45,
        "providers": {},       # per-provider overrides: {name: {api_key, model, base_url}}
    },
    "market": {
        "watchlist": [
            "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF",
            "NZDUSD", "EURJPY", "GBPJPY", "XAUUSD", "BTCUSD",
        ],
        "htf": "M15",
        "ltf": "M1",
        "candles_htf": 300,
        "candles_ltf": 180,
        "min_confidence": 62,       # analyst score threshold (0-100)
        "max_spread_atr": 0.35,     # reject when spread > 0.35 x ATR(M15)
        "min_atr_pct": 0.02,        # dead market filter (% of price)
        "sessions": ["any"],        # any | london | newyork | london_ny | asia
    },
    "risk": {
        "risk_per_trade_pct": 1.0,
        "max_daily_loss_pct": 3.0,
        "max_drawdown_pct": 8.0,
        "max_open_trades": 3,
        "max_positions_per_symbol": 1,
        "min_rr": 1.5,
        "breakeven_at_r": 1.0,
        "partial_tp_pct": 0,        # 0 = disabled
        "max_spread_multiple": 0.45,
        "margin_buffer_pct": 25.0,
        "leverage_cap": 0,          # 0 = broker value
    },
    "strategy": {
        "engine": "auto",           # auto = best-of ensemble | custom = user text
        "active": [
            "trend_pullback", "breakout_retest", "liquidity_sweep",
            "orderblock_fvg", "ema_stack_momentum", "mean_reversion_bb",
        ],
        "custom_text": "",
        "custom_rules": {},
        "entry_tf": "M1",
        "confirm_tf": "M15",
    },
    "grind": {
        "enabled": False,
        "profit_target_usd": 50.0,
        "profit_target_pct": 0.0,
        "aggression": 5,            # 1..10 -> lot multiplier curve
        "risk_per_trade_pct": 1.5,
        "max_trades_per_minute": 1,
        "max_trades_per_hour": 6,
        "max_trades_per_day": 20,
        "max_concurrent": 4,
        "compound": True,
        "trail_to_breakeven": True,
        "time_stop_minutes": 45,
        "stop_on_target": True,
        "daily_loss_limit_pct": 5.0,
    },
    "engine": {
        "mode": "idle",             # idle | auto | strategy | grind
        "paper": True,              # SAFETY: paper trading default
        "scan_interval": 12,        # seconds between scans
        "manage_interval": 5,       # seconds between position management ticks
        "auto_execute": True,       # supervisor may execute without asking
        "max_signals_per_scan": 2,
    },
    "ui": {"port": 8765, "open_browser": True},
}

_LOCK = threading.RLock()
_CACHE = None


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _chmod_private(path: str) -> None:
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


def load_settings() -> dict:
    """Load settings.json (merged over defaults)."""
    global _CACHE
    with _LOCK:
        disk = {}
        if os.path.exists(SETTINGS_FILE):
            try:
                with open(SETTINGS_FILE, "r", encoding="utf-8") as fh:
                    disk = json.load(fh)
            except Exception:
                disk = {}
        merged = _deep_merge(DEFAULT_SETTINGS, disk)
        _CACHE = merged
        return copy.deepcopy(merged)


def save_settings(new_settings: dict) -> dict:
    """Merge + persist settings atomically. Secrets file gets 0600."""
    global _CACHE
    with _LOCK:
        merged = _deep_merge(DEFAULT_SETTINGS, new_settings)
        tmp = SETTINGS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(merged, fh, indent=2)
        os.replace(tmp, SETTINGS_FILE)
        _chmod_private(SETTINGS_FILE)
        _CACHE = merged
        return copy.deepcopy(merged)


def patch_settings(partial: dict) -> dict:
    current = _CACHE or load_settings()
    return save_settings(_deep_merge(current, partial))


def settings(refresh: bool = False) -> dict:
    global _CACHE
    with _LOCK:
        if _CACHE is None or refresh:
            return load_settings()
        return copy.deepcopy(_CACHE)


def redact(settings_dict: dict) -> dict:
    """Return a copy safe to send to the UI (secrets masked)."""
    out = copy.deepcopy(settings_dict)
    if out.get("mt5", {}).get("password"):
        out["mt5"]["password"] = "••••••••"
    if out.get("llm", {}).get("api_key"):
        out["llm"]["api_key"] = "••••••••"
    provs = out.get("llm", {}).get("providers", {}) or {}
    for p in provs.values():
        if isinstance(p, dict) and p.get("api_key"):
            p["api_key"] = "••••••••"
    return out


def write_cred_file(login: str, password: str, server: str) -> str:
    """Write the shell credentials file consumed by the ARIA launcher."""
    path = os.path.join(DATA_DIR, ".mt5_credentials.env")


    def q(v: str) -> str:
        return "'" + str(v).replace("'", "'\"'\"'") + "'"

    with open(path, "w", encoding="utf-8") as fh:
        fh.write(f"MT5_LOGIN={q(login)}\nMT5_PASSWORD={q(password)}\nMT5_SERVER={q(server)}\n")
    _chmod_private(path)
    return path


def journal(entry: dict) -> None:
    """Append a line to the audit journal."""
    try:
        entry = dict(entry)
        entry.setdefault("ts", time.time())
        with open(JOURNAL_FILE, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, default=str) + "\n")
    except Exception:
        pass


def read_journal(limit: int = 200) -> list:
    if not os.path.exists(JOURNAL_FILE):
        return []
    out = []
    with open(JOURNAL_FILE, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except Exception:
                continue
    return out[-limit:]
