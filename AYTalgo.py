#!/usr/bin/env python3
"""
AYTalgo — AI Trading Automation Dashboard
=========================================
Run:   python3 AYTalgo.py
Then:  the dashboard opens in a browser window (or a native webview with --webview)

Options
-------
  --port 8765        dashboard port
  --no-browser       headless (server only — for tests / automation)
  --webview          open in a native pywebview window instead of the browser
  --backend auto|mcp|direct|sim   MT5 connection backend for the initial connect
  --host 127.0.0.1

Works identically on macOS and Windows (stdlib only at runtime).
"""
from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from aytalgo import config  # noqa: E402


def _free_port(start: int) -> int:
    for p in range(start, start + 25):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    return start


def _banner(url: str, port: int, st: dict) -> None:
    line = "═" * 62
    print(f"\n{line}\n  AYTalgo {config.VERSION} — AI Trading Automation Dashboard\n{line}")
    print(f"  Dashboard : {url}")
    print(f"  MT5 link  : {st.get('mode')} · connected={st.get('connected')}")
    if st.get("error"):
        print(f"  link note : {st['error'][:120]}")
    print(f"  Data      : {config.DATA_DIR}")
    print(f"  Stop      : Ctrl+C\n{line}\n")


def _open_window(url: str, webview: bool = False) -> bool:
    """Try pywebview first (when asked), then the system browser."""
    if webview:
        try:
            import webview  # type: ignore
            webview.create_window("AYTalgo — AI Trading Automation", url, width=1460, height=940,
                                  min_size=(1080, 700), confirm_close=False)
            webview.start()
            return True
        except Exception as exc:
            print(f"[aytalgo] webview unavailable ({exc}); falling back to the browser")
    try:
        webbrowser.open(url)
        return True
    except Exception as exc:
        print(f"[aytalgo] could not open a browser automatically: {exc}")
        return False


def main() -> int:
    ap = argparse.ArgumentParser(description="AYTalgo — AI Trading Automation Dashboard")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--webview", action="store_true")
    ap.add_argument("--backend", default="", choices=["", "auto", "mcp", "direct", "sim"])
    ap.add_argument("--no-connect", action="store_true")
    args = ap.parse_args()

    s = config.settings()
    want_port = args.port or int(s.get("ui", {}).get("port") or 8765)
    port = _free_port(want_port)
    if port != want_port:
        print(f"[aytalgo] port {want_port} busy → using {port}")

    from aytalgo.mt5link import LINK
    from aytalgo import server

    # Bring MT5 online (never fatal — the dashboard can connect from the login prompt)
    st = {"mode": "disconnected", "connected": False}
    if not args.no_connect:
        backend = args.backend or s.get("mt5", {}).get("mode") or "auto"
        try:
            st = LINK.connect(mode=backend)
        except Exception as exc:  # pragma: no cover
            st = {"mode": "disconnected", "connected": False, "error": str(exc)}

    httpd = server.serve(port, args.host)
    t = threading.Thread(target=httpd.serve_forever, name="aytalgo-http", daemon=True)
    t.start()

    url = f"http://{args.host}:{port}"
    _banner(url, port, st)
    print(f"  Backend   : {LINK.mode}  ({LINK.server_info.get('name', 'n/a')} {LINK.server_info.get('version', '')})")

    if args.no_browser:
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            print("\n[aytalgo] shutting down…")
    else:
        opened = _open_window(url, webview=args.webview)
        if not opened:
            print(f"[aytalgo] open {url} manually in your browser")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            print("\n[aytalgo] shutting down…")

    try:
        httpd.shutdown()
    except Exception:
        pass
    try:
        LINK.disconnect()
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
