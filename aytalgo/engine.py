"""
engine.py — the AYTalgo orchestration loop.

One Engine, three modes:
    auto      : Researcher → Analyst → RiskManager → Supervisor (watchlist)
    strategy  : same pipeline, but driven by the user's own strategy text
    grind     : same pipeline + profit-target, aggression scaling, trade-rate caps
"""
from __future__ import annotations

import threading
import time

from . import config, risk, strategies
from .agents import ANALYST, FEED, RESEARCHER, RISK_MANAGER, SUPERVISOR, session_now
from .mt5link import LINK
from .store import STORE

IDLE, RUNNING, STOPPING = "idle", "running", "stopping"


class Engine:
    def __init__(self):
        self._lock = threading.RLock()
        self.status = IDLE
        self.mode = "idle"
        self.thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.started_at = 0.0
        self.scans = 0
        self.last_scan_at = 0.0
        self.last_scan_ms = 0
        self.last_brief: dict | None = None
        self.last_setups: list[dict] = []
        self.last_plans: list[dict] = []
        self.pending_approval: list[dict] = []
        self.grind = {}
        self.last_error = ""
        self.scan_now_flag = False

    # ------------------------------------------------------------------ start
    def start(self, mode: str = "auto") -> dict:
        with self._lock:
            if self.status == RUNNING:
                return {"ok": False, "message": f"already running in {self.mode} mode"}
            if not LINK.connected:
                st = LINK.connect()
                if not st.get("connected"):
                    return {"ok": False, "message": f"MT5 not connected: {st.get('error')}"}
            s = config.settings()
            if mode == "strategy":
                rules = self.strategy_rules(s)
                if not (s.get("strategy", {}).get("custom_text") or "").strip() and not rules:
                    return {"ok": False, "message": "Strategy Mode needs strategy text — add it in Strategy Mode first"}
            self.mode = mode
            self.status = RUNNING
            self.started_at = time.time()
            self._stop.clear()
            self.scans = 0
            self.last_error = ""
            if mode == "grind":
                acc = self._safe_account()
                g = s.get("grind", {})
                start_eq = float(acc.get("equity") or 0)
                target = float(g.get("profit_target_usd") or 0)
                if g.get("profit_target_pct"):
                    target = start_eq * float(g["profit_target_pct"]) / 100.0
                self.grind = {"start_equity": start_eq, "target_usd": target, "started_at": time.time(),
                              "realised": 0.0, "hit": False, "stopped_reason": ""}
                config.patch_settings({"grind": {"enabled": True}})
            self.thread = threading.Thread(target=self._loop, name="aytalgo-engine", daemon=True)
            self.thread.start()
            STORE.emit("system", f"Engine started in {mode.upper()} mode "
                                 f"({'PAPER' if s.get('engine', {}).get('paper', True) else 'LIVE'})",
                       "engine", "success")
            config.journal({"event": "engine_start", "mode": mode})
            return {"ok": True, "message": f"{mode} mode running", "mode": mode}

    def stop(self, reason: str = "user") -> dict:
        with self._lock:
            if self.status != RUNNING:
                return {"ok": True, "message": "already idle"}
            self._stop.set()
            self.status = STOPPING
            STORE.emit("system", f"Engine stopping ({reason})…", "engine", "warn")
            return {"ok": True, "message": "stopping"}

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                s = config.settings()
                self._tick(s)
            except Exception as exc:
                self.last_error = str(exc)[:300]
                STORE.emit("error", f"Engine loop error: {self.last_error}", "engine", "error")
            iv = max(2, int(config.settings().get("engine", {}).get("scan_interval", 12)))
            self._stop.wait(iv)
        with self._lock:
            self.status = IDLE
            self.mode = "idle"
            STORE.emit("system", "Engine stopped", "engine", "info")
            config.journal({"event": "engine_stop"})

    # ------------------------------------------------------------------ tick
    def _tick(self, s: dict) -> None:
        now = time.time()
        e = s.get("engine", {})
        manage_iv = max(2, int(e.get("manage_interval", 5)))
        scan_iv = max(3, int(e.get("scan_interval", 12)))
        if not LINK.connected:
            st = LINK.connect()
            if not st.get("connected"):
                STORE.emit("error", f"MT5 reconnect failed: {st.get('error')}", "engine", "error")
                return
        # risk management runs more often than the scan
        if not hasattr(self, "_last_manage") or now - self._last_manage >= manage_iv:
            self._last_manage = now
            try:
                SUPERVISOR.manage(s)
            except Exception as exc:
                STORE.emit("error", f"manage loop error: {exc}", "supervisor", "error")
        if self.scan_now_flag or now - self.last_scan_at >= scan_iv:
            self.scan_now_flag = False
            self.scan_once(self.mode)
        if self.mode == "grind":
            self._grind_check(s)

    # ------------------------------------------------------------------ scan
    def strategy_rules(self, s: dict | None = None) -> dict:
        s = s or config.settings()
        st = s.get("strategy", {})
        rules = dict(st.get("custom_rules") or {})
        text = (st.get("custom_text") or "").strip()
        if text:
            parsed = strategies.parse_strategy_text(text)
            for k, v in parsed.items():
                rules.setdefault(k, v)
        return rules

    def scan_once(self, mode: str = "auto", force: bool = True) -> dict:
        with self._lock:
            t0 = time.time()
            s = config.settings()
            m = s.get("market", {})
            watch = [w for w in (m.get("watchlist") or []) if w]
            htf, ltf = m.get("htf", "M15"), m.get("ltf", "M1")
            if not watch:
                return {"ok": False, "message": "watchlist is empty"}
            if not LINK.connected:
                st = LINK.connect()
                if not st.get("connected"):
                    return {"ok": False, "message": f"MT5 not connected: {st.get('error')}"}
            self.scans += 1
            brief = RESEARCHER.scan(watch, htf, ltf, int(m.get("candles_htf", 300)), int(m.get("candles_ltf", 180)))
            self.last_brief = {k: v for k, v in brief.items() if k not in ("candles", "snapshots")}

            active = s.get("strategy", {}).get("active") or list(strategies.ENGINE_FUNCS)
            rules: dict = {}
            if mode == "strategy":
                rules = self.strategy_rules(s)
                rules["min_confidence"] = float(m.get("min_confidence", 62))
                eng = rules.get("engines")
                if eng:
                    active = [e for e in eng if e in strategies.ENGINE_FUNCS] or active
                if rules:
                    ANALYST.say(f"Strategy Mode rules → {strategies.rules_summary(rules)}", "info", "analysis")
            elif mode == "auto":
                rules = s.get("strategy", {}).get("custom_rules") or {}

            setups = ANALYST.analyse(brief, s, rules=rules, active=active)
            self.last_setups = setups
            if not setups:
                self.last_scan_at = time.time()
                self.last_scan_ms = int((time.time() - t0) * 1000)
                return {"ok": True, "setups": 0, "executed": 0, "brief": self.last_brief}

            account = LINK.account()
            positions = LINK.positions()
            counts = self._trade_counts()
            plans = RISK_MANAGER.plan(setups, account, positions, s, mode=mode, trade_counts=counts)
            self.last_plans = plans
            confirmed = SUPERVISOR.confirm(plans, s, mode=mode)
            executed = []
            paper = bool(s.get("engine", {}).get("paper", True))
            auto_exec = bool(s.get("engine", {}).get("auto_execute", True))
            if auto_exec:
                for p in confirmed:
                    if p.get("approved"):
                        res = SUPERVISOR.execute(p, s, mode=mode, paper=paper)
                        executed.append({"plan": p, "result": res})
            else:
                self.pending_approval = [p for p in confirmed if p.get("approved")]
                if self.pending_approval:
                    SUPERVISOR.say(f"{len(self.pending_approval)} trade plan(s) awaiting your confirmation",
                                   "warn", "signal")
            self.last_scan_at = time.time()
            self.last_scan_ms = int((time.time() - t0) * 1000)
            return {"ok": True, "setups": len(setups), "plans": len(plans),
                    "executed": len([e for e in executed if e['result'].get('ok')]),
                    "pending_approval": len(self.pending_approval), "brief": self.last_brief,
                    "ms": self.last_scan_ms}

    # ------------------------------------------------------------------ helpers
    def _safe_account(self) -> dict:
        try:
            return LINK.account()
        except Exception:
            return {}

    def _trade_counts(self) -> dict:
        now = time.time()
        opened = [float(t.get("opened_at") or 0) for t in STORE.trades]
        return {
            "per_minute": sum(1 for x in opened if now - x <= 60),
            "per_hour": sum(1 for x in opened if now - x <= 3600),
            "per_day": sum(1 for x in opened if now - x <= 86400),
            "total": len(opened),
        }

    def _grind_check(self, s: dict) -> None:
        g = s.get("grind", {})
        if not self.grind:
            return
        acc = self._safe_account()
        eq = float(acc.get("equity") or 0)
        start = float(self.grind.get("start_equity") or 0)
        if start <= 0:
            return
        gain = eq - start
        self.grind["equity"] = eq
        self.grind["gain_usd"] = round(gain, 2)
        self.grind["gain_pct"] = round(gain / start * 100.0, 3)
        self.grind["realised"] = STORE.trade_stats().get("net_pnl", 0.0)
        target = float(self.grind.get("target_usd") or 0)
        self.grind["progress_pct"] = round(min(100.0, max(0.0, gain / target * 100.0)), 1) if target > 0 else 0.0
        if target > 0 and gain >= target and g.get("stop_on_target", True) and not self.grind.get("hit"):
            self.grind["hit"] = True
            self.grind["stopped_reason"] = f"profit target reached (+${gain:.2f})"
            STORE.emit("system", f"🎯 GRIND TARGET HIT: +${gain:.2f} ({self.grind['gain_pct']}%) — stopping the engine",
                       "engine", "success")
            config.journal({"event": "grind_target", "gain": gain, "target": target})
            self.stop("grind target reached")
            return
        loss_limit = float(g.get("daily_loss_limit_pct", 5.0))
        if self.grind.get("gain_pct", 0) <= -abs(loss_limit):
            self.grind["stopped_reason"] = f"grind loss limit hit ({self.grind['gain_pct']}%)"
            STORE.emit("system", f"🛑 GRIND LOSS LIMIT: {self.grind['gain_pct']}% — stopping the engine",
                       "engine", "warn")
            self.stop("grind loss limit")

    def approve(self, plan_index: int) -> dict:
        with self._lock:
            if plan_index < 0 or plan_index >= len(self.pending_approval):
                return {"ok": False, "message": "no such plan"}
            p = self.pending_approval.pop(plan_index)
            s = config.settings()
            res = SUPERVISOR.execute(p, s, mode=self.mode or "auto",
                                     paper=bool(s.get("engine", {}).get("paper", True)))
            return {"ok": res.get("ok", False), "result": res}

    def reject(self, plan_index: int) -> dict:
        with self._lock:
            if 0 <= plan_index < len(self.pending_approval):
                p = self.pending_approval.pop(plan_index)
                SUPERVISOR.say(f"Plan rejected by user: {p['symbol']} {p['side']}", "info", "signal")
                return {"ok": True}
            return {"ok": False, "message": "no such plan"}

    def snapshot(self) -> dict:
        return {
            "status": self.status, "mode": self.mode, "scans": self.scans,
            "started_at": self.started_at, "last_scan_at": self.last_scan_at,
            "last_scan_ms": self.last_scan_ms, "last_error": self.last_error,
            "grind": self.grind, "pending_approval": self.pending_approval,
            "last_setups": self.last_setups[-6:], "last_plans": self.last_plans[-6:],
            "trade_counts": self._trade_counts(),
            "last_brief": {k: v for k, v in (self.last_brief or {}).items() if k != "market"},
            "last_market": (self.last_brief or {}).get("market", {}),
        }


ENGINE = Engine()
