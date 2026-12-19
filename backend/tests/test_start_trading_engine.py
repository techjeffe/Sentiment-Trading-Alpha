"""Start Trading must hand the new symbol to the trading engine (#99)."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.append(str(Path(__file__).resolve().parents[1]))

from routers import trade_list


def test_start_trading_runs_engine_on_tracked_set_plus_symbol(monkeypatch):
    calls = {}

    class FakeDb:
        def close(self):
            calls["closed"] = True

    async def fake_run(*, db, symbols, trigger_source, **kw):
        calls["symbols"] = symbols
        calls["trigger"] = trigger_source
        return object()

    monkeypatch.setattr(trade_list, "SessionLocal", lambda: FakeDb())
    import services.app_config as app_config
    import routers.analysis as analysis
    monkeypatch.setattr(app_config, "get_or_create_app_config",
                        lambda db: SimpleNamespace(tracked_symbols=["SPY", "qqq"]))
    monkeypatch.setattr(analysis, "run_analysis_for_pending_articles", fake_run)

    asyncio.run(trade_list._run_engine_for_started_symbol("inbx"))

    assert calls["symbols"] == ["SPY", "QQQ", "INBX"]
    assert calls["trigger"] == "start_trading"
    assert calls["closed"] is True


def test_start_trading_engine_failure_is_swallowed(monkeypatch):
    class FakeDb:
        def close(self):
            pass

    async def boom(**kw):
        raise RuntimeError("llm down")

    monkeypatch.setattr(trade_list, "SessionLocal", lambda: FakeDb())
    import services.app_config as app_config
    import routers.analysis as analysis
    monkeypatch.setattr(app_config, "get_or_create_app_config",
                        lambda db: SimpleNamespace(tracked_symbols=["SPY"]))
    monkeypatch.setattr(analysis, "run_analysis_for_pending_articles", boom)

    asyncio.run(trade_list._run_engine_for_started_symbol("TSN"))  # must not raise
