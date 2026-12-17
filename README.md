<div align="center">

# AYTalgo

### AI Trading Automation Dashboard for MetaTrader 5

**Four cooperating AI subagents · M15 structure + M1 execution · live SSE dashboard · backtest lab · 16 LLM providers**

![Version](https://img.shields.io/badge/version-1.0.0-2563eb?style=flat-square)
[![Python](https://img.shields.io/badge/python-3.9%2B-3776ab?style=flat-square&logo=python&logoColor=white)](https://www.python.org/downloads/)
[![Dependencies](https://img.shields.io/badge/runtime%20deps-none-22c55e?style=flat-square)](#zero-dependency-by-design)
[![Platform](https://img.shields.io/badge/platform-macOS%20%7C%20Windows-6b7280?style=flat-square)](#installation)
[![MT5](https://img.shields.io/badge/MetaTrader%205-MCP%20stdio%20bridge-0ea5e9?style=flat-square)](#-how-the-mt5-mcp-bridge-works)
[![Tests](https://img.shields.io/badge/tests-43%20passing-16a34a?style=flat-square)](#-testing)
[![Paper by default](https://img.shields.io/badge/safety-paper%20trading%20default-f59e0b?style=flat-square)](#-safety-model)
[![License](https://img.shields.io/badge/license-MIT-blue?style=flat-square)](./LICENSE)

[Quick start](#-quick-start) · [Architecture](#-architecture) · [Agent pipeline](#-the-four-subagents) · [Modes](#-operating-modes) · [Backtest](#-backtest-lab) · [AI models](#-ai-models) · [Safety](#-safety-model) · [API](#-http-api) · [Troubleshooting](#-troubleshooting)

<img src="docs/dashboard_overview.png" alt="AYTalgo dashboard — overview" width="100%">

</div>

---

## 📖 Overview

**AYTalgo** is a self-hosted, multi-agent trading desk that wraps MetaTrader 5 in a
complete research → analysis → risk → execution pipeline, all visible in a live web
dashboard.

It is not a black box indicator bot. Every decision is **explained, scored, gated and
journaled**. Four specialist agents hand work to each other the same way a prop desk
does — and the dashboard shows you exactly what each one saw, and why it said yes or no.

| | |
|---|---|
| **Runs on** | macOS and Windows, identical code path |
| **Runtime** | Python 3.9+ — **zero third-party dependencies** (stdlib only) |
| **UI** | Local web dashboard served on `127.0.0.1:8765`, or a native `pywebview` window |
| **Market data** | MetaTrader 5 via MCP stdio bridge (or native `MetaTrader5` module, or offline simulator) |
| **Streaming** | Server-Sent Events — equity, positions, agents and plans update live every 1.5 s |
| **Safety** | Paper trading is **ON by default**. Live orders are opt-in and double-confirmed |
| **Backtesting** | Event-driven, conservative fills, mirrors live risk rules |
| **AI** | Quant engine works standalone; 14 LLM providers can be layered on top for research notes and a review verdict |

---

## 🚀 Quick start

### Installation

```bash
git clone https://github.com/aycodewith-tech/aytalgo.git
cd aytalgo
python3 app.py
```

That's it. No `pip install` required — the server, the agents, the indicators, the
backtester and the dashboard are all pure standard-library Python.

### Launch

```bash
python3 AYTalgo.py                # server + dashboard opens in your browser
python3 AYTalgo.py --webview      # native desktop window (needs: pip install pywebview)
python3 AYTalgo.py --no-browser   # headless server (tests / automation)
python3 AYTalgo.py --backend sim  # offline simulator, no MT5 required
python3 AYTalgo.py --port 8899    # custom port
```

Or just double-click the launcher:

| Platform | Launcher |
|----------|----------|
| macOS | `run.command` |
| Windows | `run.bat` |

### Sign in

The dashboard opens with a **trading-account prompt** — no config files to edit by hand.

| Field | Example |
|-------|---------|
| MT5 login | `5856944` |
| Password | your MT5 password |
| Server | `Deriv-Demo` |
| Backend | `auto` (MCP → direct → simulator) |

Credentials are stored locally with `chmod 600` in `data/settings.json` and never leave
your machine. Nothing is sent anywhere except your broker and (optionally) the LLM
provider you configure.

---

## 🏗 Architecture

```
                          ┌──────────────────────────────┐
                          │   Browser / WebView UI        │
                          │   index.html · styles.css     │
                          │   app.js  (no CDN, no build)  │
                          └───────────────┬──────────────┘
                         SSE /api/stream  │  REST /api/*
                                          ▼
   ┌──────────────────────────────────────────────────────────────────────┐
   │  server.py — stdlib ThreadingHTTPServer (REST + SSE, 1.5 s push)     │
   └───────────────┬──────────────────────────────────────────────────────┘
                   │
                   ▼
   ┌──────────────────────────────────────────────────────────────────────┐
   │  engine.py — orchestration loop                                      │
   │  modes: auto  ·  strategy  ·  grind                                  │
   └───┬──────────────┬──────────────┬──────────────┬─────────────────────┘
       │              │              │              │
       ▼              ▼              ▼              ▼
 ┌──────────┐  ┌────────────┐  ┌────────────┐  ┌──────────────┐
 │Researcher│→ │  Analyst   │→ │Risk Manager│→ │  Supervisor  │
 └────┬─────┘  └─────┬──────┘  └─────┬──────┘  └──────┬───────┘
      │              │               │                │
      │        strategies.py    risk.py         execution
      │        6 engines        sizing,         paper / live
      │        indicators.py    guard rails     + management
      │              │               │                │
      └──────────────┴───────────────┴────────────────┘
                             │
                             ▼
   ┌──────────────────────────────────────────────────────────────────────┐
   │  mt5link.py — one interface, three backends                          │
   │  1. MCP stdio JSON-RPC  → metatrader-mcp-server (25 tools)           │
   │  2. direct              → MetaTrader5 Python module (Windows)        │
   │  3. sim                 → built-in deterministic simulator           │
   └───────────────────────────────┬──────────────────────────────────────┘
                                   ▼
                      MetaTrader 5 terminal  ──▶  Broker
```

### Repository layout

```
AYTalgo.py              entry point — starts the server, opens the window
run.command / run.bat   one-click launchers (macOS / Windows)

aytalgo/
  config.py             settings, secret storage (0600), paths, journal
  store.py              event bus + trade store
  mt5link.py            MCP stdio client · direct MetaTrader5 · simulator
  indicators.py         pure-Python TA core (20+ indicators & structures)
  strategies.py         6 strategy engines + ensemble + strategy-text parser
  risk.py               position sizing, margin, guard rails, daily tracker
  llm.py                16-provider router, model listing, connection tests
  agents.py             Researcher · Analyst · RiskManager · Supervisor
  engine.py             orchestration loop (auto / strategy / grind)
  backtest.py           event-driven backtester
  server.py             REST + SSE HTTP server
  web/
    index.html          dashboard markup
    styles.css          theme
    app.js              live client (vanilla JS, no build step)

tests/test_aytalgo.py   43 unit + integration tests
data/                   settings.json · trades.json · journal.jsonl
                        agent_activity.jsonl · backtests/
logs/                   app.log · http.log
docs/                   dashboard screenshots
```

### Zero-dependency by design

No numpy, no pandas, no build step, no CDN, no `node_modules`. Indicators are
hand-written (SMA, EMA, RSI-Wilder, ATR-Wilder, MACD, Bollinger, Stochastic,
ADX/DI, session VWAP, swing structure, BOS/CHoCH, S/R clustering, fair-value gaps,
order blocks, liquidity sweeps, candle patterns, RSI divergence). The same code runs
unmodified on macOS and Windows — and there is nothing to break when you update Python.

---

## 🧠 The four subagents

```
🔭 Researcher  ──▶  🧠 Analyst  ──▶  🛡 Risk Manager  ──▶  ⚖ Supervisor
```

| Agent | Responsibility | Emits |
|-------|----------------|-------|
| **🔭 Researcher** | Scans every watchlist symbol on **M15 (HTF) + M1 (LTF)**: bid/ask, spread, ATR %, ATR ratio, trend, RSI, ADX, EMA stack, session, data staleness. Optional LLM macro note. | market brief |
| **🧠 Analyst** | Runs the enabled strategy engines against both timeframes, scores confluence, applies dead-market and spread filters, ranks setups. Optional LLM review overlay. | ranked setups |
| **🛡 Risk Manager** | Lot sizing from `risk% × equity` and the real SL distance, TP geometry for the chosen R multiple, margin estimate, and **every** guard rail. | approved / vetoed plans |
| **⚖ Supervisor** | Fresh-price drift check, final confirmation gate, execution (paper or live), post-trade verification on the broker, then position management: breakeven at +1R, time stop, SL/TP tracking, reconciliation. | orders + audit trail |

Every message, score, veto and fill streams to the **Live Activity** feed and is
persisted to `data/agent_activity.jsonl` and `data/journal.jsonl`.

<img src="docs/dashboard_agents.png" alt="AYTalgo — live agent activity" width="100%">

---

## 🎛 Operating modes

### Auto Mode — the full research desk

Point it at your watchlist and press start. The four agents run the complete pipeline
end to end on a schedule you control: research → analyse → size → gate → execute →
manage. You can also run a single **Scan** to see what the desk *would* do without
committing anything.

### Strategy Mode — teach it your own edge

Describe your strategy in plain English (or your own rules) and AYTalgo converts it
into machine-enforceable parameters, applies it through the same four-agent pipeline,
and lets you backtest it before you risk a cent.

> *"I trade trend pullbacks and liquidity sweeps, RSI below 40, ADX above 22,
> RR 2, risk 0.5%, long only"*

```json
{
  "min_rr": 2,
  "rsi_buy": 40,
  "min_adx": 22,
  "risk_pct": 0.5,
  "side": "BUY",
  "engines": ["ema_stack_momentum", "liquidity_sweep", "trend_pullback"]
}
```

An LLM can assist the parsing when configured; without one, a deterministic
keyword/regex parser does the job offline.

### Grind Mode — target-driven compounding

Built for aggressive, goal-oriented sessions. You set the target, the engine
compounds toward it and **stops itself** when the target or the loss limit is reached.

| Control | What it does |
|---------|--------------|
| **Profit target** | `$` or `%` — the session ends when equity hits it |
| **Aggression (1–10)** | Scales position size from `0.5×` to `2.8×` the base risk |
| **Risk per trade** | `%` of equity risked per position |
| **Trade-rate caps** | Max trades per **minute**, per **hour**, per **day** |
| **Max concurrent positions** | Hard exposure ceiling |
| **Daily loss limit** | Emergency brake on the session |
| **Time stop** | Force-flat after N minutes |
| **Breakeven trail** | Move SL to entry once the trade reaches +1R |
| **Self-stop at target** | Engine halts cleanly and writes a session report |

---

## 📐 Strategy library

| Engine | Edge it hunts |
|--------|---------------|
| `trend_pullback` | HTF trend + LTF pullback into EMA20 with rejection |
| `breakout_retest` | Break of structure (BOS) followed by a retest hold |
| `liquidity_sweep` | Wick through a prior swing then reclaim — stop-hunt reversal |
| `orderblock_fvg` | Entry from a fresh fair-value gap / order block |
| `ema_stack_momentum` | EMA 9 > 20 > 50 stack + ADX ≥ 22 + MACD expansion |
| `mean_reversion_bb` | Bollinger 2σ exhaustion + RSI + divergence inside a range |

The Analyst blends signals from every enabled engine into a **single confluence score
(0–100)**, and only setups above `min_confidence` (default **62**) reach the Risk
Manager. Filters drop illiquid and dead-market conditions before they waste capital:

* `spread > 0.35 × ATR(M15)` → rejected
* `ATR(M15) < 0.02 % of price` → rejected (dead market)
* session filter (`any` / `london` / `newyork` / `london_ny` / `asia`)

---

## 🛡 Safety model

AYTalgo is built so the **dangerous path is the hard path**.

* **Paper trading is ON by default.** The Supervisor records simulated fills and
  tracks them against live prices. Nothing is sent to the broker.
* **Live orders are opt-in.** You must flip the sidebar switch *and* confirm the
  prompt. The setting is persisted, so the dashboard always tells you which mode you
  are in.
* **Guard rails are enforced before any order leaves the machine:**

  | Rail | Default |
  |------|---------|
  | Risk per trade | 1.0 % of equity |
  | Max daily loss | 3.0 % |
  | Max drawdown (session) | 8.0 % |
  | Max open trades | 3 |
  | Max positions per symbol | 1 |
  | Minimum R:R | 1.5 |
  | Max spread / ATR | 0.35 |
  | Stop tighter than 1.8 × spread | **vetoed** |
  | Margin buffer | enforced |
  | Fresh-price drift check | enforced at execution |
  | Grind trade-rate caps | enforced |

* **An LLM can never bypass risk.** The model may `APPROVE`, `BOOST` or `REJECT` a
  setup with a short rationale — but it cannot override a veto, resize a position or
  place an order.
* **Full audit trail.** Every decision, veto and fill is appended to
  `data/journal.jsonl`.

> ⚠️ **Before going live:** in MetaTrader 5 enable
> **Tools → Options → Expert Advisors → Allow algorithmic trading**.

---

## 📊 Backtest Lab

* Rebuilds the **same HTF/LTF context the live Analyst sees** — the higher timeframe
  is resampled from the lower timeframe with proper OHLC aggregation, so there is no
  look-ahead and no mismatch between live and simulated views.
* **Conservative fills:** if the stop and the target are both touched inside the same
  bar, the **stop wins**.
* **Mirrors the live risk rules:** signals whose stop distance is below `1.8 × spread`
  are skipped and counted, exactly as the Risk Manager would veto them.
* **Reports:** net return %, win rate, profit factor, expectancy in R, max drawdown,
  Sharpe, per-strategy breakdown, equity curve, and the full trade log.

**What it taught us about M1 scalping:** on a 1.7-pip-spread symbol, the spread — not
the chart pattern — is the binding constraint. That finding is why the Risk Manager
now vetoes stops that cannot survive the spread.

---

## 🤖 AI models

The quant engine is **fully functional with no LLM at all** — AI is an optional
research layer, never a dependency.

**16 provider profiles**, each with a real **Test connection** button (round-trips a
completion and lists available models) and autofill of known models:

| Category | Providers |
|----------|-----------|
| **Frontier** | OpenAI · Anthropic Claude · Google Gemini · xAI Grok · Mistral |
| **Reasoning & open models** | DeepSeek · Qwen (DashScope) · Groq · Together · Perplexity · Fireworks |
| **Aggregators** | OpenRouter |
| **Local, keyless** | Ollama · LM Studio |
| **Other** | Custom OpenAI-compatible endpoint · `none` (pure quant) |

Keys can be set **per provider** or globally, with auto-detected base URLs you can
override. When an LLM is enabled it contributes:

1. a **macro/research note** to the Researcher brief, and
2. a **review verdict** (`APPROVE` / `BOOST` / `REJECT` + rationale) on the top
   setups for the Supervisor.

Local Ollama was verified end-to-end (real round-trip completion), and invalid API
keys return the genuine provider errors (OpenAI 401, Anthropic 401, Gemini 400).

---

## 🔌 How the MT5 MCP bridge works

AYTalgo speaks the exact protocol of
[`ariadng/metatrader-mcp-server`](https://mcpservers.org/servers/ariadng/metatrader-mcp-server)
(PyPI `metatrader-mcp-server`) — **25 MCP tools over stdio JSON-RPC**, served by FastMCP.

```
{"mcpServers": {"metatrader": {
  "command": "metatrader-mcp-server",
  "args": ["--login", "YOUR_LOGIN", "--password", "YOUR_PASSWORD",
           "--server", "YOUR_SERVER", "--transport", "stdio"]}}}
```

**What the investigation turned up — and how AYTalgo handles it:**

| Finding | Consequence in AYTalgo |
|---------|------------------------|
| `place_market_order` accepts **only** `(symbol, volume, type)` — no SL/TP | The Supervisor places the market order, parses the position id from the reply, then immediately calls `modify_position(id, stop_loss, take_profit)`. `place_pending_order` *does* accept SL/TP and is used for limit entries. |
| Timeframes are `M1 … MN1` (case-insensitive) | Validated client-side before every request |
| Candles come back as **CSV, newest first** — `time,open,high,low,close,tick_volume,spread,real_volume` | Parsed and re-sorted ascending into the unified candle model |
| Symbols come back newline-separated; positions as CSV (header only when flat) | Normalised to dicts; an empty book parses as `[]`, never as an error |
| `account_type` in `get_account_info` mis-maps `trade_mode` | Ignored — the server name (`Deriv-Demo`) is authoritative |
| `MetaTrader5` Python wheels exist **only for Windows** | See platform notes below |
| Broker symbol naming varies (`frxEURUSD` fails, `EURUSD` works) | AYTalgo resolves and validates every symbol against `get_symbols` before use |

### Platform notes

**macOS** — MetaTrader 5 runs inside the Wine bottle bundled with `MetaTrader 5.app`, and the
`MetaTrader5` Python package has no macOS build. AYTalgo therefore drives the Wine-side
launcher that ARIA registers (`~/.aria/mcp/metatrader-mcp/run-metatrader-mcp.sh`) and
passes credentials through `MT5_CRED_FILE`.

**Windows / Linux** — AYTalgo launches `metatrader-mcp-server --login … --password …
--server … --transport stdio` directly, or binds to the native `MetaTrader5` module.

**Anywhere** — `--backend sim` runs a deterministic offline simulator so you can
exercise the whole UI, agent pipeline and backtester with no terminal at all.

> **Troubleshooting `IPC initialize failed … -10003`** — the terminal isn't running.
> Open MetaTrader 5 and log in once, then press **Reconnect** in Settings.

---

## 🌐 HTTP API

The dashboard is just a client of a small, documented REST API — script it, hook it
into your own tooling, or build your own UI.

| Method | Endpoint | Purpose |
|--------|----------|---------|
| `GET` | `/api/state` | Full snapshot: account, positions, agents, engine, events |
| `GET` | `/api/stream` | **SSE** — pushes the snapshot every 1.5 s |
| `GET` | `/api/candles` | OHLC candles for a symbol/timeframe |
| `GET` | `/api/quote` | Latest bid/ask |
| `GET` | `/api/journal` | Audit journal |
| `GET` | `/api/health` | Liveness + link state |
| `GET` | `/api/llm/providers` | Provider catalogue + model hints |
| `GET` | `/api/symbols` | Broker symbol search |
| `POST` | `/api/connect` · `/api/disconnect` | Login / log out of MT5 |
| `POST` | `/api/settings` | Update settings (risk, watchlist, LLM, mode) |
| `POST` | `/api/engine/start` · `/api/engine/stop` | Start / stop Auto, Strategy, Grind |
| `POST` | `/api/engine/scan` | One-shot pipeline run without committing |
| `POST` | `/api/engine/approve` · `/api/engine/reject` | Human gate on a plan |
| `POST` | `/api/backtest` | Run the Backtest Lab |
| `POST` | `/api/strategy/parse` | Strategy text → machine rules |
| `POST` | `/api/llm/test` · `/api/llm/models` | Test a provider / list its models |
| `POST` | `/api/close` | Close a position |
| `POST` | `/api/watchlist/add` · `/api/watchlist/remove` | Manage the watchlist |

---

## 🧪 Testing

```bash
python3 -m pytest tests/test_aytalgo.py -q     # 43 tests
# or, with no dependencies at all:
python3 tests/test_aytalgo.py
```

The suite covers indicators, the six strategy engines, strategy-text parsing, risk
sizing and every guard rail, the simulator, the backtester, the LLM router, the HTTP
API and a full four-agent pipeline run.

**Verified live against a Deriv-Demo account:** account read (`balance 8,973.30`,
`equity 8,973.30`, leverage `1:1000`), a full watchlist scan (11/11 symbols tradable →
8 setups → 8 plans → 2 paper fills, with correct vetoes such as
*"stop 0.00006 < 1.8 × spread 0.00007"*), a Grind session with the per-minute cap
enforcing correctly (2/2), and a backtest on real MT5 M1/M15 candles.

---

## 🩺 Troubleshooting

| Symptom | Fix |
|---------|-----|
| `MT5 not connected` | Open MetaTrader 5 and log in once, then press **Reconnect** in Settings |
| `IPC initialize failed … -10003` | The terminal isn't running — start MetaTrader 5 |
| `Failed to select symbol` | The broker uses a different symbol name — search it in the watchlist picker |
| `Invalid timeframe` | Use `M1 … MN1` |
| Volume rejected | Broker lot-step limits — the Risk Manager clamps to `min_lot` / `max_lot` |
| `metatrader-mcp-server` missing (Windows) | `pip install metatrader-mcp-server` |
| Port already in use | `python3 AYTalgo.py --port 8899` (or stop the old process) |
| No LLM responses | AI is optional — the quant engine runs standalone |
| Dashboard stale | Check `/api/health`; the browser reconnects to the SSE stream automatically |

---

## 🤝 Contributing

Issues and pull requests are welcome. Please:

1. Keep the **zero-dependency** rule — stdlib only for anything on the runtime path.
2. Add a test for every behavioural change (`tests/test_aytalgo.py`).
3. Never weaken a guard rail without a documented reason.
4. Run `python3 -m pytest tests/test_aytalgo.py -q` before opening a PR.

---

## ⚖️ Disclaimer

**Trading foreign exchange, CFDs, indices and crypto on margin carries a high level of
risk and may not be suitable for all investors. You can lose more than your initial
deposit.** Leverage magnifies both gains and losses.

AYTalgo is a **software tool**, not financial advice, not a signal service, and not a
guarantee of profit. Backtested and simulated results do not predict future
performance. Market conditions change, spreads widen, slippage happens, and software
has bugs.

**You are solely responsible for every order you authorise.** Start on a demo account,
verify every setting, and never trade money you cannot afford to lose.

---

<div align="center">

**AYTalgo v1.0.0** · MIT License · Built for traders who want to see the reasoning, not just the result.

</div>
