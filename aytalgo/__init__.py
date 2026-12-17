"""
AYTalgo — AI Trading Automation Dashboard
=========================================
A professional, multi-agent MetaTrader 5 trading automation platform.

Subagents
---------
    Researcher   -> scans the market / watchlist, builds the context brief
    Analyst      -> finds & scores setups on HTF (M15) + LTF (M1)
    RiskManager  -> position sizing, TP/SL geometry, exposure & guard rails
    Supervisor   -> final confirmation gate + order execution + audit trail

Modes
-----
    Auto Mode      : the 4 subagents run the full pipeline on the watchlist
    Strategy Mode  : the user's own strategy text is parsed into rules + backtested
    Grind Mode     : profit-target driven aggressive compounding engine

This package is pure standard-library at runtime (plus optional pywebview)
so it runs identically on macOS and Windows.
"""

__version__ = "1.0.0"
__app_name__ = "AYTalgo"
