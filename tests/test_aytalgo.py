#!/usr/bin/env python3
"""
AYTalgo test-suite (unit + integration, isolated data dir, no real orders).

Run:  python3 tests/test_aytalgo.py        (or python3 -m pytest tests -q)
"""
import json
import math
import os
import random
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# isolate all persistence before importing the package
_TMP = tempfile.mkdtemp(prefix="aytalgo_test_")
os.environ["AYTALGO_DATA_DIR"] = _TMP

from aytalgo import config, indicators as ind, risk, strategies, llm, backtest  # noqa: E402
from aytalgo.mt5link import LINK, SimBroker, SIM_SPECS  # noqa: E402


def make_candles(n=300, start=100.0, drift=0.0, vol=0.004, seed=1, tf="M15"):
    rng = random.Random(seed)
    bars, price = [], start
    for i in range(n):
        o = price
        c = o * (1 + drift + rng.gauss(0, vol))
        hi = max(o, c) * (1 + abs(rng.gauss(0, vol * 0.5)))
        lo = min(o, c) * (1 - abs(rng.gauss(0, vol * 0.5)))
        bars.append({"time": f"2026-01-01 {i // 4:02d}:{(i % 4) * 15:02d}:00+00:00", "open": o, "high": hi,
                     "low": lo, "close": c, "volume": rng.randint(10, 500)})
        price = c
    return bars


class TestIndicators(unittest.TestCase):
    def test_sma_ema(self):
        v = [1, 2, 3, 4, 5, 6]
        s = ind.sma(v, 3)
        self.assertIsNone(s[1]); self.assertAlmostEqual(s[2], 2.0); self.assertAlmostEqual(s[5], 5.0)
        e = ind.ema(v, 3)
        self.assertAlmostEqual(e[2], 2.0); self.assertGreater(e[3], 2.0); self.assertAlmostEqual(e[-1], 5.0, places=1)

    def test_rsi_bounds(self):
        up = [100 + i for i in range(40)]
        r = ind.rsi(up, 14)
        self.assertGreater(r[-1], 99)
        down = [100 - i for i in range(40)]
        self.assertLess(ind.rsi(down, 14)[-1], 1)
        # zig-zag stays in range
        rng = random.Random(3); zz = [100 + rng.gauss(0, 1) for _ in range(200)]
        rr = ind.rsi(zz, 14)[-1]
        self.assertTrue(0 <= rr <= 100)

    def test_atr_positive(self):
        c = make_candles(120)
        a = ind.atr(c, 14)
        self.assertIsNone(a[5]); self.assertIsNotNone(a[-1]); self.assertGreater(a[-1], 0)

    def test_macd_bb_stoch_adx(self):
        c = make_candles(260)
        m, s, h = ind.macd(ind.closes(c))
        self.assertIsNotNone(m[-1]); self.assertIsNotNone(h[-1])
        bu, bm, bl, bw = ind.bollinger(ind.closes(c))
        self.assertGreater(bu[-1], bm[-1]); self.assertLess(bl[-1], bm[-1])
        k, d = ind.stochastic(c)
        self.assertTrue(0 <= k[-1] <= 100); self.assertTrue(0 <= d[-1] <= 100)
        ad, pdi, mdi = ind.adx(c)
        self.assertIsNotNone(ad[-1]); self.assertGreaterEqual(ad[-1], 0)

    def test_vwap_and_structure(self):
        c = make_candles(200, drift=0.002, vol=0.002, seed=5)
        v = ind.vwap_session(c)
        self.assertIsNotNone(v[-1])
        st = ind.structure(c)
        self.assertIn(st["trend"], ("bullish", "bearish", "ranging"))
        self.assertTrue(len(st["swings"]) > 0)

    def test_snapshot_full(self):
        c = make_candles(300)
        s = ind.snapshot(c)
        self.assertTrue(s["ok"])
        for k in ("ema9", "ema20", "ema50", "rsi", "atr", "adx", "structure", "sr", "sweep", "patterns"):
            self.assertIn(k, s)
        self.assertEqual(len(s["candles_tail"]), 90)

    def test_fvg_and_ob_and_sweep(self):
        c = make_candles(200, vol=0.002, seed=9)
        self.assertIsInstance(ind.fair_value_gaps(c), list)
        self.assertIsInstance(ind.order_blocks(c), list)
        sw = ind.liquidity_sweep(c)
        self.assertIn("bullish", sw)


class TestStrategies(unittest.TestCase):
    def _snap(self, **over):
        base = {
            "ok": True, "price": 1.0500, "ema9": 1.0495, "ema20": 1.0490, "ema50": 1.0480, "ema200": 1.0400,
            "rsi": 50.0, "atr": 0.0010, "atr_pct": 0.1, "macd_hist": 0.0001, "stoch_k": 50, "stoch_d": 50,
            "adx": 28.0, "plus_di": 25, "minus_di": 15, "bb_upper": 1.0530, "bb_mid": 1.0500, "bb_lower": 1.0470,
            "structure": {"trend": "bullish", "bos": None, "last_swing_high": 1.0520, "last_swing_low": 1.0450,
                          "high_labels": ["HH"], "low_labels": ["HL"]},
            "sweep": {"bullish": False, "bearish": False}, "patterns": {"engulfing": None, "pin": None},
            "divergence": None, "fvg": [], "order_blocks": [],
            "trend_up": True, "trend_down": False, "stack_bull": True, "stack_bear": False, "above_200": True,
            "adx_trend": True, "vol_regime": "normal", "high": 1.0505, "low": 1.0495,
        }
        base.update(over)
        return base

    def test_trend_pullback_buy(self):
        htf = self._snap(); ltf = self._snap(price=1.0491, rsi=45.0,
                                              patterns={"engulfing": "bullish", "pin": None})
        sig = strategies.s_trend_pullback("EURUSD", htf, ltf, [], [], {})
        self.assertIsNotNone(sig)
        self.assertEqual(sig["side"], "BUY")
        self.assertLess(sig["sl"], sig["entry"]); self.assertGreater(sig["tp2"], sig["entry"])
        self.assertTrue(sig["confidence"] > 50)

    def test_trend_pullback_none_when_extended(self):
        htf = self._snap(); ltf = self._snap(price=1.0600)
        self.assertIsNone(strategies.s_trend_pullback("EURUSD", htf, ltf, [], [], {}))

    def test_ema_stack_buy(self):
        htf = self._snap(); ltf = self._snap()
        sig = strategies.s_ema_stack_momentum("EURUSD", htf, ltf, [], [], {})
        self.assertIsNotNone(sig); self.assertEqual(sig["side"], "BUY")

    def test_liquidity_sweep_sell(self):
        htf = self._snap(trend_up=False, trend_down=True, stack_bull=False, stack_bear=True, above_200=False)
        ltf = self._snap(sweep={"bearish": True, "bullish": False, "prior_high": 1.0510},
                         rsi=72.0, patterns={"engulfing": "bearish", "pin": "shooting_star"})
        sig = strategies.s_liquidity_sweep("EURUSD", htf, ltf, [], [], {})
        self.assertIsNotNone(sig); self.assertEqual(sig["side"], "SELL")

    def test_mean_reversion(self):
        htf = self._snap(trend_up=False, trend_down=False, stack_bull=False, adx=14.0, adx_trend=False)
        ltf = self._snap(price=1.0460, bb_lower=1.0470, rsi=26.0, adx=14.0, adx_trend=False,
                         divergence="bullish_divergence", patterns={"engulfing": None, "pin": "hammer"})
        sig = strategies.s_mean_reversion_bb("EURUSD", htf, ltf, [], [], {})
        self.assertIsNotNone(sig); self.assertEqual(sig["side"], "BUY")

    def test_ensemble_conflict_penalty(self):
        htf = self._snap(); ltf = self._snap()
        res = strategies.evaluate("EURUSD", htf, ltf, [], [])
        self.assertIn(res["side"], ("BUY", "SELL", None))
        self.assertTrue(0 <= res["confidence"] <= 100)

    def test_parse_strategy_text(self):
        r = strategies.parse_strategy_text(
            "I trade trend pullbacks and breakout retests, RSI below 35, ADX above 25, RR 2.5, risk 0.5%, max 2 trades, short only")
        self.assertAlmostEqual(r["min_rr"], 2.5); self.assertEqual(r["rsi_buy"], 35.0)
        self.assertEqual(r["min_adx"], 25.0); self.assertEqual(r["risk_pct"], 0.5)
        self.assertEqual(r["side"], "SELL")
        self.assertIn("trend_pullback", r["engines"]); self.assertIn("breakout_retest", r["engines"])
        self.assertEqual(strategies.parse_strategy_text(""), {})


class TestRisk(unittest.TestCase):
    def test_unit_values(self):
        self.assertEqual(risk.unit_value("EURUSD", 1.07), 100000.0)
        self.assertAlmostEqual(risk.unit_value("USDJPY", 149.5), 100000 / 149.5, places=3)
        self.assertEqual(risk.unit_value("XAUUSD", 4300), 100.0)
        self.assertEqual(risk.unit_value("Volatility 75 Index", 43000), 1.0)
        self.assertEqual(risk.unit_value("BTCUSD", 45000), 1.0)

    def test_lot_sizing(self):
        # $100 risk, 15-pip stop on EURUSD → 0.66 lots (100 / (0.0015*100000))
        self.assertAlmostEqual(risk.lots_for_risk(100, 0.0015, 100000), 0.66, places=2)
        self.assertAlmostEqual(risk.lots_for_risk(90, 3.0, 100), 0.30, places=2)
        self.assertEqual(risk.lots_for_risk(0, 0.001, 100000), 0.0)
        self.assertGreaterEqual(risk.lots_for_risk(1, 0.001, 100000), 0.01)  # clamped to min lot

    def test_round_volume_step(self):
        self.assertEqual(risk.round_volume(0.1234, 0.01), 0.12)
        self.assertEqual(risk.round_volume(5.678, 0.1), 5.6)

    def test_margin(self):
        self.assertAlmostEqual(risk.margin_required(1.0, 1.07, 100000, 1000), 107.0, places=2)

    def test_r_multiple(self):
        self.assertAlmostEqual(risk.r_multiple(1.0, 0.99, 1.02, "BUY"), 2.0)
        self.assertAlmostEqual(risk.r_multiple(1.0, 1.01, 0.98, "SELL"), 2.0)

    def test_aggression_monotonic(self):
        vals = [risk.aggression_multiplier(i) for i in range(1, 11)]
        self.assertEqual(vals, sorted(vals)); self.assertLess(vals[0], vals[-1])

    def test_validate_guard_rails(self):
        acc = {"equity": 10000, "free_margin": 9000}
        cfg = {"min_rr": 1.5, "max_daily_loss_pct": 3, "max_drawdown_pct": 8, "max_open_trades": 2,
               "max_positions_per_symbol": 1, "margin_buffer_pct": 25, "max_spread_multiple": 0.45}
        sig = {"symbol": "EURUSD", "rr": 2.0, "margin_estimate": 100}
        v = risk.validate_signal(sig, acc, [], cfg)
        self.assertTrue(v["approved"], v["reasons"])
        self.assertFalse(risk.validate_signal(sig, acc, [{"symbol": "EURUSD"}], cfg)["approved"])
        self.assertFalse(risk.validate_signal(sig, acc, [], cfg, daily_loss_pct=4.0)["approved"])
        self.assertFalse(risk.validate_signal(sig, acc, [], cfg, drawdown_pct=9.0)["approved"])
        self.assertFalse(risk.validate_signal({**sig, "rr": 1.0}, acc, [], cfg)["approved"])
        self.assertFalse(risk.validate_signal(sig, acc, [], cfg, spread=0.0005, atr=0.0005)["approved"])

    def test_daily_tracker(self):
        t = risk.DailyTracker()
        t.roll(10000); t.roll(11000); t.roll(9500)
        s = t.state(9500)
        self.assertAlmostEqual(s["drawdown_pct"], (11000 - 9500) / 11000 * 100, places=3)
        self.assertAlmostEqual(s["daily_loss_pct"], 5.0, places=3)


class TestSimBroker(unittest.TestCase):
    def setUp(self):
        LINK.connect(mode="sim", force=True)

    def tearDown(self):
        LINK.disconnect()

    def test_account_and_prices(self):
        acc = LINK.account()
        self.assertEqual(acc["leverage"], 1000); self.assertGreater(acc["balance"], 0)
        p = LINK.price("EURUSD")
        self.assertGreater(p["ask"], p["bid"])

    def test_candles_shape_and_order(self):
        c = LINK.candles("EURUSD", "M15", 120)
        self.assertEqual(len(c), 120)
        self.assertTrue(all(c[i]["time"] <= c[i + 1]["time"] for i in range(len(c) - 1)))
        self.assertTrue(all(x["high"] >= x["low"] for x in c))

    def test_order_lifecycle(self):
        before = LINK.account()["balance"]
        r = LINK.market_order("EURUSD", "BUY", 0.1, sl=1.05, tp=1.10)
        self.assertTrue(r["ok"], r)
        self.assertIsNotNone(r["position_id"])
        pos = LINK.positions()
        self.assertEqual(len(pos), 1)
        self.assertEqual(pos[0]["type"], "BUY")
        self.assertAlmostEqual(pos[0]["sl"], 1.05)
        mod = LINK.call("modify_position", id=r["position_id"], stop_loss=1.055, take_profit=1.11)
        self.assertFalse(mod.get("error"))
        c = LINK.close_position(r["position_id"])
        self.assertFalse(c.get("error"))
        self.assertEqual(len(LINK.positions()), 0)

    def test_symbols_listing(self):
        syms = LINK.symbols("*EUR*")
        self.assertIn("EURUSD", syms)

    def test_pipeline_scan_paper(self):
        from aytalgo.engine import ENGINE
        config.patch_settings({"market": {"watchlist": ["EURUSD", "GBPUSD", "XAUUSD", "BTCUSD"],
                                          "min_confidence": 50},
                               "engine": {"paper": True, "auto_execute": True}})
        res = ENGINE.scan_once("auto")
        self.assertTrue(res["ok"])
        self.assertGreaterEqual(res["setups"], 0)
        for t in [x for x in __import__("aytalgo.store", fromlist=["STORE"]).STORE.open_trades()]:
            self.assertTrue(t["paper"]); self.assertGreater(t["volume"], 0)
            self.assertGreater(t["sl"], 0); self.assertGreater(t["tp"], 0)


class TestBacktest(unittest.TestCase):
    def test_backtest_synthetic(self):
        data = make_candles(700, start=1.07, drift=0.0002, vol=0.0012, seed=11, tf="M1")
        r = backtest.run("EURUSD", ltf="M1", htf="M15", ltf_candles=data, htf_candles=None,
                         min_confidence=50, tp_rr=2.0, spread=0.0001, start_equity=10000)
        self.assertTrue(r["ok"], r.get("error"))
        self.assertEqual(r["bars"], 700)
        self.assertGreaterEqual(r["trades"], 0)
        self.assertIn("equity_curve", r); self.assertIn("trade_log", r)
        self.assertGreaterEqual(r["max_drawdown_pct"], 0)
        if r["trades"]:
            t = r["trade_log"][0]
            for k in ("entry", "sl", "tp", "r", "pnl", "result"):
                self.assertIn(k, t)

    def test_backtest_not_enough_data(self):
        r = backtest.run("EURUSD", ltf_candles=make_candles(40))
        self.assertFalse(r["ok"])


class TestConfigLLM(unittest.TestCase):
    def test_settings_roundtrip_and_redaction(self):
        config.patch_settings({"mt5": {"login": "12345", "password": "secret"},
                               "llm": {"api_key": "sk-abc", "provider": "openai"}})
        s = config.settings(refresh=True)
        self.assertEqual(s["mt5"]["login"], "12345")
        r = config.redact(s)
        self.assertEqual(r["mt5"]["password"], "••••••••")
        self.assertEqual(r["llm"]["api_key"], "••••••••")
        self.assertEqual(s["mt5"]["password"], "secret")

    def test_cred_file_quoting(self):
        p = config.write_cred_file("5856944", "p@ss'word", "Deriv-Demo")
        self.assertTrue(os.path.exists(p))
        txt = open(p).read()
        self.assertIn("MT5_LOGIN='5856944'", txt)
        self.assertIn("MT5_SERVER='Deriv-Demo'", txt)
        mode = oct(os.stat(p).st_mode)[-3:]
        self.assertEqual(mode, "600")

    def test_providers_include_required_families(self):
        ids = [p["id"] for p in llm.provider_meta()]
        for need in ("openai", "anthropic", "gemini", "deepseek", "groq", "openrouter", "qwen", "ollama", "custom"):
            self.assertIn(need, ids)
        self.assertGreaterEqual(len(ids), 15)

    def test_chat_without_key_fails_cleanly(self):
        r = llm.chat({"llm": {"provider": "none"}}, [{"role": "user", "content": "hi"}])
        self.assertFalse(r["ok"])
        r2 = llm.chat({"llm": {"provider": "openai", "api_key": "", "model": "gpt-4o-mini",
                               "base_url": "http://127.0.0.1:9"}}, [{"role": "user", "content": "hi"}], max_tokens=4)
        self.assertFalse(r2["ok"])

    def test_parse_json_block(self):
        self.assertEqual(llm.parse_json_block('```json\n{"verdict":"APPROVE","note":"x"}\n```')["verdict"], "APPROVE")
        self.assertEqual(llm.parse_json_block('noise {"a":1} trailing')["a"], 1)
        self.assertIsNone(llm.parse_json_block("no json here"))

    def test_is_enabled(self):
        self.assertFalse(llm.is_enabled({"llm": {"enabled": False, "provider": "openai", "api_key": "x"}}))
        self.assertTrue(llm.is_enabled({"llm": {"enabled": True, "provider": "openai", "api_key": "x"}}))
        self.assertTrue(llm.is_enabled({"llm": {"enabled": True, "provider": "ollama"}}))


class TestServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        LINK.connect(mode="sim", force=True)
        from aytalgo import server
        cls.httpd = server.serve(8931, "127.0.0.1")
        cls.t = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.t.start()
        time.sleep(0.7)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        LINK.disconnect()

    def _get(self, path):
        import urllib.request
        with urllib.request.urlopen("http://127.0.0.1:8931" + path, timeout=15) as r:
            return r.status, r.read().decode()

    def _post(self, path, body):
        import urllib.request
        req = urllib.request.Request("http://127.0.0.1:8931" + path, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read().decode())

    def test_health(self):
        code, body = self._get("/api/health")
        self.assertEqual(code, 200)
        d = json.loads(body); self.assertTrue(d["ok"]); self.assertEqual(d["mode"], "sim")

    def test_index_and_assets(self):
        for path, needle in (("/", "AYTalgo"), ("/styles.css", "--cyan"), ("/app.js", "connectStream")):
            code, body = self._get(path)
            self.assertEqual(code, 200); self.assertIn(needle, body)

    def test_state_has_all_sections(self):
        code, body = self._get("/api/state")
        d = json.loads(body)
        for k in ("link", "account", "agents", "engine", "trades", "events", "settings", "clock", "strategies"):
            self.assertIn(k, d)
        self.assertEqual(len(d["agents"]), 4)
        self.assertEqual(d["settings"]["mt5"]["password"] in ("", "••••••••"), True)

    def test_settings_patch_and_secret_masking(self):
        code, d = self._post("/api/settings", {"risk": {"risk_per_trade_pct": 0.75}})
        self.assertTrue(d["ok"]); self.assertAlmostEqual(d["settings"]["risk"]["risk_per_trade_pct"], 0.75)
        # posting the mask back must not destroy the stored secret
        self._post("/api/settings", {"mt5": {"password": "topsecret"}})
        self._post("/api/settings", {"mt5": {"password": "••••••••"}})
        self.assertEqual(config.settings(refresh=True)["mt5"]["password"], "topsecret")

    def test_strategy_parse_endpoint(self):
        code, d = self._post("/api/strategy/parse", {"text": "breakout retest with ADX above 20, RR 3"})
        self.assertTrue(d["ok"]); self.assertEqual(d["rules"]["min_rr"], 3.0)

    def test_backtest_endpoint(self):
        code, d = self._post("/api/backtest", {"symbol": "EURUSD", "ltf": "M1", "htf": "M15",
                                               "candles": 600, "min_confidence": 55, "tp_rr": 2.0})
        self.assertTrue(d.get("ok"), d.get("error")); self.assertGreater(d["bars"], 0)

    def test_watchlist_endpoints(self):
        code, d = self._post("/api/watchlist/add", {"symbol": "NZDUSD"})
        self.assertTrue(d["ok"]); self.assertIn("NZDUSD", d["watchlist"])
        code, d = self._post("/api/watchlist/remove", {"symbol": "NZDUSD"})
        self.assertNotIn("NZDUSD", d["watchlist"])

    def test_llm_providers_endpoint(self):
        code, body = self._get("/api/llm/providers")
        d = json.loads(body); self.assertGreaterEqual(len(d["providers"]), 15)


if __name__ == "__main__":
    unittest.main(verbosity=2)
