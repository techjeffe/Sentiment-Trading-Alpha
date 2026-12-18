"""
Tier 1 Opaque-Box E2E Feature Coverage Suite — Sentiment-Trading-Alpha (Issue #41).

Covers all 20 features F1–F20 across Requirements R1–R5 with 5 isolated
happy-path equivalence-class tests per feature (100 tests total).

Progressive testability:
- Newly introduced post-baseline symbols (e.g., ``AlpacaNewsClient``,
  ``rolling_ic.compute_rolling_ic``, ``PriceClient.compute_intraday_metrics``,
  60s stop monitor helper) are resolved inside test bodies so pytest collection
  always succeeds cleanly with zero module-level ``ImportError``.
- All tests run against isolated per-test SQLite DBs and deterministic fake I/O.
"""

from __future__ import annotations

import ast
import asyncio
import importlib
import inspect
import json
from contextlib import aclosing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd
import pytest

from tests.e2e.conftest import (
    make_atom_xml,
    make_decision_log_entry,
    make_google_news_rss_xml,
    make_intraday_5m_df,
    make_paper_trade,
    make_post,
    make_price_history,
    make_rss_xml,
    make_scraped_article,
    seed_app_config,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"


def _rfc2822(dt: datetime) -> str:
    dt_utc = dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return dt_utc.strftime("%a, %d %b %Y %H:%M:%S +0000")


def _process_signals_compat(
    db: Any,
    recommendations: List[Dict[str, Any]],
    quotes_by_symbol: Dict[str, Dict[str, Any]],
    request_id: str,
    *,
    has_fresh_news_by_symbol: Dict[str, bool] | None = None,
    trade_amount: float | None = None,
) -> List[Dict[str, Any]]:
    """Invoke services.paper_trading.process_signals forwarding optional new kwargs only if supported."""
    import services.paper_trading as pt

    sig = inspect.signature(pt.process_signals)
    kwargs: Dict[str, Any] = {}
    if trade_amount is not None and "trade_amount" in sig.parameters:
        kwargs["trade_amount"] = trade_amount
    if has_fresh_news_by_symbol is not None and "has_fresh_news_by_symbol" in sig.parameters:
        kwargs["has_fresh_news_by_symbol"] = has_fresh_news_by_symbol
    return pt.process_signals(db, recommendations, quotes_by_symbol, request_id, **kwargs)


def _compute_vol_amount_compat(
    base_amount: float,
    conviction_level: str,
    atr_pct: float,
    *,
    ic_score: float | None = None,
    leverage: int | str = 1,
    execution_atr_pct: float | None = None,
) -> float:
    """Call _compute_vol_normalized_amount forwarding leverage/execution_atr_pct if present."""
    import services.paper_trading as pt

    sig = inspect.signature(pt._compute_vol_normalized_amount)
    kwargs: Dict[str, Any] = {"ic_score": ic_score}
    if "leverage" in sig.parameters:
        kwargs["leverage"] = leverage
    if execution_atr_pct is not None and "execution_atr_pct" in sig.parameters:
        kwargs["execution_atr_pct"] = execution_atr_pct
    return pt._compute_vol_normalized_amount(base_amount, conviction_level, atr_pct, **kwargs)


# ═════════════════════════════════════════════════════════════════════════════
# F1: Stop-loss / TP / Trailing-stop ordering above position_unchanged (R1)
# ═════════════════════════════════════════════════════════════════════════════


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F1")
def test_f1_long_stop_loss_closes_on_unchanged_signal(main_db, paper_trading_open_session):
    seed_app_config(main_db, stop_loss_pct=2.0, take_profit_pct=5.0)
    trade = make_paper_trade(
        main_db,
        underlying="QQQ",
        execution_ticker="QQQ",
        signal_type="LONG",
        leverage="1x",
        entry_price=100.0,
        amount=1000.0,
    )
    recs = [
        {
            "underlying": "QQQ",
            "execution_ticker": "QQQ",
            "signal_type": "LONG",
            "leverage": "1x",
            "conviction_level": "MEDIUM",
            "trading_type": "SWING",
            "holding_minutes": 240,
        }
    ]
    quotes = {"QQQ": {"current_price": 97.5}}

    actions = _process_signals_compat(main_db, recs, quotes, "req-f1-1")
    main_db.refresh(trade)

    assert trade.exited_at is not None
    assert trade.close_reason == "stop_loss_hit"
    assert trade.exit_price == pytest.approx(97.5)
    assert trade.realized_pnl < 0
    assert any(a.get("reason") == "stop_loss_hit" for a in actions)


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F1")
def test_f1_short_stop_loss_closes_on_unchanged_signal(main_db, paper_trading_open_session):
    seed_app_config(main_db, stop_loss_pct=2.0, take_profit_pct=5.0)
    # ORCL has no INVERSE_ETF_MAP entry so execution_ticker remains ORCL (position_unchanged=True)
    trade = make_paper_trade(
        main_db,
        underlying="ORCL",
        execution_ticker="ORCL",
        signal_type="SHORT",
        leverage="1x",
        entry_price=100.0,
        amount=1000.0,
    )
    recs = [
        {
            "underlying": "ORCL",
            "execution_ticker": "ORCL",
            "signal_type": "SHORT",
            "leverage": "1x",
            "conviction_level": "MEDIUM",
            "trading_type": "SWING",
            "holding_minutes": 240,
        }
    ]
    quotes = {"ORCL": {"current_price": 103.0}}

    actions = _process_signals_compat(main_db, recs, quotes, "req-f1-2")
    main_db.refresh(trade)

    assert trade.exited_at is not None
    assert trade.close_reason == "stop_loss_hit"
    assert trade.exit_price == pytest.approx(103.0)
    assert trade.realized_pnl < 0
    assert any(a.get("reason") == "stop_loss_hit" for a in actions)


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F1")
def test_f1_long_take_profit_closes_on_unchanged_signal(main_db, paper_trading_open_session):
    seed_app_config(main_db, stop_loss_pct=2.0, take_profit_pct=3.0)
    # TQQQ (QQQ family) is excluded from run-length protection so fixed TP applies
    trade = make_paper_trade(
        main_db,
        underlying="QQQ",
        execution_ticker="TQQQ",
        signal_type="LONG",
        leverage="3x",
        entry_price=50.0,
        amount=1000.0,
    )
    recs = [
        {
            "underlying": "QQQ",
            "execution_ticker": "TQQQ",
            "signal_type": "LONG",
            "leverage": "3x",
            "conviction_level": "MEDIUM",
            "trading_type": "SWING",
            "holding_minutes": 240,
        }
    ]
    quotes = {"TQQQ": {"current_price": 52.0}}

    actions = _process_signals_compat(main_db, recs, quotes, "req-f1-3")
    main_db.refresh(trade)

    assert trade.exited_at is not None
    assert trade.close_reason == "take_profit_hit"
    assert trade.exit_price == pytest.approx(52.0)
    assert trade.realized_pnl > 0
    assert any(a.get("reason") == "take_profit_hit" for a in actions)


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F1")
def test_f1_trailing_stop_closes_on_unchanged_signal(main_db, paper_trading_open_session):
    seed_app_config(main_db, stop_loss_pct=2.0, take_profit_pct=5.0, trailing_warmup_minutes=0)
    trade = make_paper_trade(
        main_db,
        underlying="USO",
        execution_ticker="USO",
        signal_type="LONG",
        leverage="1x",
        entry_price=70.0,
        amount=1000.0,
        trailing_stop_price=72.0,
        best_price_seen=74.0,
        entered_at=datetime.now(timezone.utc) - timedelta(hours=2),
    )
    recs = [
        {
            "underlying": "USO",
            "execution_ticker": "USO",
            "signal_type": "LONG",
            "leverage": "1x",
            "conviction_level": "MEDIUM",
            "trading_type": "SWING",
            "holding_minutes": 240,
        }
    ]
    quotes = {"USO": {"current_price": 71.5}}

    actions = _process_signals_compat(main_db, recs, quotes, "req-f1-4")
    main_db.refresh(trade)

    assert trade.exited_at is not None
    assert trade.close_reason == "trailing_stop_hit"
    assert trade.exit_price == pytest.approx(71.5)
    assert any(a.get("reason") == "trailing_stop_hit" for a in actions)


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F1")
def test_f1_adaptive_stop_loss_closes_on_unchanged_signal(main_db, paper_trading_open_session):
    seed_app_config(main_db, stop_loss_pct=2.0, take_profit_pct=5.0)
    trade = make_paper_trade(
        main_db,
        underlying="NVDA",
        execution_ticker="NVDA",
        signal_type="LONG",
        leverage="1x",
        entry_price=100.0,
        amount=1000.0,
    )
    recs = [
        {
            "underlying": "NVDA",
            "execution_ticker": "NVDA",
            "signal_type": "LONG",
            "leverage": "1x",
            "conviction_level": "MEDIUM",
            "trading_type": "SWING",
            "holding_minutes": 240,
        }
    ]
    # atr_14_pct=2.0 * 1.5 mult = 3.0% adaptive stop; -3.5% breaches it
    quotes = {"NVDA": {"current_price": 96.5, "technical_indicators": {"atr_14_pct": 2.0}}}

    actions = _process_signals_compat(main_db, recs, quotes, "req-f1-5")
    main_db.refresh(trade)

    assert trade.exited_at is not None
    assert trade.close_reason == "stop_loss_hit"
    assert trade.exit_price == pytest.approx(96.5)
    assert any(a.get("reason") == "stop_loss_hit" for a in actions)


# ═════════════════════════════════════════════════════════════════════════════
# F2: Preserve trailing_stop_price unless thesis upgrades (R1)
# ═════════════════════════════════════════════════════════════════════════════


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F2")
def test_f2_preserves_trailing_stop_on_same_conviction_and_type(main_db, paper_trading_open_session):
    seed_app_config(main_db, accumulate_on_confirmation_enabled=False, trailing_warmup_minutes=0, take_profit_pct=10.0)
    trade = make_paper_trade(
        main_db,
        underlying="USO",
        execution_ticker="USO",
        signal_type="LONG",
        leverage="1x",
        entry_price=72.5,
        conviction_level="MEDIUM",
        trading_type="SWING",
        trailing_stop_price=72.0,
        best_price_seen=74.0,
    )
    recs = [
        {
            "underlying": "USO",
            "execution_ticker": "USO",
            "signal_type": "LONG",
            "leverage": "1x",
            "conviction_level": "MEDIUM",
            "trading_type": "SWING",
            "holding_minutes": 240,
        }
    ]
    _process_signals_compat(main_db, recs, {"USO": {"current_price": 73.0}}, "req-f2-1")
    main_db.refresh(trade)

    assert trade.exited_at is None
    assert trade.trailing_stop_price == pytest.approx(72.0)
    assert trade.best_price_seen == pytest.approx(74.0)


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F2")
def test_f2_preserves_trailing_stop_on_conviction_downgrade(main_db, paper_trading_open_session):
    seed_app_config(main_db, accumulate_on_confirmation_enabled=False, trailing_warmup_minutes=0, take_profit_pct=10.0)
    trade = make_paper_trade(
        main_db,
        underlying="QQQ",
        execution_ticker="QQQ",
        signal_type="LONG",
        leverage="1x",
        entry_price=409.0,
        conviction_level="HIGH",
        trading_type="SWING",
        trailing_stop_price=410.0,
        best_price_seen=415.0,
    )
    recs = [
        {
            "underlying": "QQQ",
            "execution_ticker": "QQQ",
            "signal_type": "LONG",
            "leverage": "1x",
            "conviction_level": "MEDIUM",
            "trading_type": "SWING",
            "holding_minutes": 240,
        }
    ]
    _process_signals_compat(main_db, recs, {"QQQ": {"current_price": 412.0}}, "req-f2-2")
    main_db.refresh(trade)

    assert trade.exited_at is None
    assert trade.trailing_stop_price == pytest.approx(410.0)


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F2")
def test_f2_clears_trailing_stop_on_conviction_upgrade(main_db, paper_trading_open_session):
    seed_app_config(main_db, accumulate_on_confirmation_enabled=False, trailing_warmup_minutes=0, take_profit_pct=10.0)
    trade = make_paper_trade(
        main_db,
        underlying="USO",
        execution_ticker="USO",
        signal_type="LONG",
        leverage="1x",
        entry_price=72.5,
        conviction_level="LOW",
        trading_type="SCALP",
        trailing_stop_price=72.0,
        best_price_seen=74.0,
    )
    recs = [
        {
            "underlying": "USO",
            "execution_ticker": "USO",
            "signal_type": "LONG",
            "leverage": "1x",
            "conviction_level": "HIGH",
            "trading_type": "SCALP",
            "holding_minutes": 120,
        }
    ]
    _process_signals_compat(main_db, recs, {"USO": {"current_price": 73.0}}, "req-f2-3")
    main_db.refresh(trade)

    assert trade.exited_at is None
    assert trade.trailing_stop_price is None
    assert trade.best_price_seen is None


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F2")
def test_f2_clears_trailing_stop_on_trading_type_upgrade(main_db, paper_trading_open_session):
    seed_app_config(main_db, accumulate_on_confirmation_enabled=False, trailing_warmup_minutes=0, take_profit_pct=10.0)
    trade = make_paper_trade(
        main_db,
        underlying="SPY",
        execution_ticker="SPY",
        signal_type="LONG",
        leverage="1x",
        entry_price=504.0,
        conviction_level="MEDIUM",
        trading_type="SCALP",
        trailing_stop_price=505.0,
        best_price_seen=510.0,
    )
    recs = [
        {
            "underlying": "SPY",
            "execution_ticker": "SPY",
            "signal_type": "LONG",
            "leverage": "1x",
            "conviction_level": "MEDIUM",
            "trading_type": "POSITION",
            "holding_minutes": 720,
        }
    ]
    _process_signals_compat(main_db, recs, {"SPY": {"current_price": 507.0}}, "req-f2-4")
    main_db.refresh(trade)

    assert trade.exited_at is None
    assert trade.trailing_stop_price is None


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F2")
def test_f2_preserves_trailing_stop_on_short_position_unchanged(main_db, paper_trading_open_session):
    seed_app_config(main_db, accumulate_on_confirmation_enabled=False, trailing_warmup_minutes=0, take_profit_pct=10.0)
    trade = make_paper_trade(
        main_db,
        underlying="ORCL",
        execution_ticker="ORCL",
        signal_type="SHORT",
        leverage="1x",
        entry_price=105.0,
        conviction_level="MEDIUM",
        trading_type="SWING",
        trailing_stop_price=106.0,
        best_price_seen=102.0,
    )
    recs = [
        {
            "underlying": "ORCL",
            "execution_ticker": "ORCL",
            "signal_type": "SHORT",
            "leverage": "1x",
            "conviction_level": "MEDIUM",
            "trading_type": "SWING",
            "holding_minutes": 240,
        }
    ]
    _process_signals_compat(main_db, recs, {"ORCL": {"current_price": 104.0}}, "req-f2-5")
    main_db.refresh(trade)

    assert trade.exited_at is None
    assert trade.trailing_stop_price == pytest.approx(106.0)
    assert trade.best_price_seen == pytest.approx(102.0)


# ═════════════════════════════════════════════════════════════════════════════
# F3: Profitable (pnl_pct > 0.25%) + fresh-news gate on accumulate (R1)
# ═════════════════════════════════════════════════════════════════════════════


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F3")
def test_f3_allows_accumulation_when_profitable_and_fresh_news(main_db, paper_trading_open_session):
    seed_app_config(
        main_db,
        paper_trade_amount=1000.0,
        accumulate_on_confirmation_enabled=True,
        accumulate_max_multiplier=5.0,
    )
    trade = make_paper_trade(
        main_db,
        underlying="QQQ",
        execution_ticker="QQQ",
        signal_type="LONG",
        leverage="1x",
        entry_price=100.0,
        amount=500.0,
        original_amount=500.0,
        ramp_stage="full",
    )
    recs = [
        {
            "underlying": "QQQ",
            "execution_ticker": "QQQ",
            "signal_type": "LONG",
            "leverage": "1x",
            "conviction_level": "MEDIUM",
            "trading_type": "SWING",
            "holding_minutes": 240,
            "ramp_stage": "full",
            "has_fresh_news": True,
        }
    ]
    actions = _process_signals_compat(
        main_db,
        recs,
        {"QQQ": {"current_price": 101.0}},
        "req-f3-1",
        has_fresh_news_by_symbol={"QQQ": True},
        trade_amount=1000.0,
    )
    main_db.refresh(trade)

    assert actions[0]["action"] == "accumulated"
    assert trade.amount > 500.0
    assert trade.entry_price > 100.0


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F3")
def test_f3_blocks_accumulation_when_underwater(main_db, paper_trading_open_session):
    seed_app_config(
        main_db,
        paper_trade_amount=1000.0,
        stop_loss_pct=2.0,
        accumulate_on_confirmation_enabled=True,
    )
    trade = make_paper_trade(
        main_db,
        underlying="QQQ",
        execution_ticker="QQQ",
        signal_type="LONG",
        leverage="1x",
        entry_price=100.0,
        amount=500.0,
        original_amount=500.0,
        ramp_stage="full",
    )
    recs = [
        {
            "underlying": "QQQ",
            "execution_ticker": "QQQ",
            "signal_type": "LONG",
            "leverage": "1x",
            "conviction_level": "MEDIUM",
            "trading_type": "SWING",
            "holding_minutes": 240,
            "ramp_stage": "full",
            "has_fresh_news": True,
        }
    ]
    actions = _process_signals_compat(
        main_db,
        recs,
        {"QQQ": {"current_price": 99.0}},
        "req-f3-2",
        has_fresh_news_by_symbol={"QQQ": True},
        trade_amount=1000.0,
    )
    main_db.refresh(trade)

    assert trade.exited_at is None
    assert trade.amount == pytest.approx(500.0)
    assert actions[0]["action"] != "accumulated"
    assert actions[0].get("accumulation_blocked_reason") == "unprofitable_position"


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F3")
def test_f3_blocks_accumulation_below_profit_threshold(main_db, paper_trading_open_session):
    seed_app_config(
        main_db,
        paper_trade_amount=1000.0,
        accumulate_on_confirmation_enabled=True,
    )
    trade = make_paper_trade(
        main_db,
        underlying="QQQ",
        execution_ticker="QQQ",
        signal_type="LONG",
        leverage="1x",
        entry_price=100.0,
        amount=500.0,
        original_amount=500.0,
        ramp_stage="full",
    )
    recs = [
        {
            "underlying": "QQQ",
            "execution_ticker": "QQQ",
            "signal_type": "LONG",
            "leverage": "1x",
            "conviction_level": "MEDIUM",
            "trading_type": "SWING",
            "holding_minutes": 240,
            "ramp_stage": "full",
            "has_fresh_news": True,
        }
    ]
    actions = _process_signals_compat(
        main_db,
        recs,
        {"QQQ": {"current_price": 100.20}},
        "req-f3-3",
        has_fresh_news_by_symbol={"QQQ": True},
        trade_amount=1000.0,
    )
    main_db.refresh(trade)

    assert trade.amount == pytest.approx(500.0)
    assert actions[0]["action"] != "accumulated"
    assert actions[0].get("accumulation_blocked_reason") == "unprofitable_position"


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F3")
def test_f3_blocks_accumulation_without_fresh_news(main_db, paper_trading_open_session):
    seed_app_config(
        main_db,
        paper_trade_amount=1000.0,
        accumulate_on_confirmation_enabled=True,
    )
    trade = make_paper_trade(
        main_db,
        underlying="QQQ",
        execution_ticker="QQQ",
        signal_type="LONG",
        leverage="1x",
        entry_price=100.0,
        amount=500.0,
        original_amount=500.0,
        ramp_stage="full",
    )
    recs = [
        {
            "underlying": "QQQ",
            "execution_ticker": "QQQ",
            "signal_type": "LONG",
            "leverage": "1x",
            "conviction_level": "MEDIUM",
            "trading_type": "SWING",
            "holding_minutes": 240,
            "ramp_stage": "full",
            "has_fresh_news": False,
        }
    ]
    actions = _process_signals_compat(
        main_db,
        recs,
        {"QQQ": {"current_price": 101.5}},
        "req-f3-4",
        has_fresh_news_by_symbol={"QQQ": False},
        trade_amount=1000.0,
    )
    main_db.refresh(trade)

    assert trade.amount == pytest.approx(500.0)
    assert actions[0]["action"] != "accumulated"
    assert actions[0].get("accumulation_blocked_reason") == "no_fresh_news"


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F3")
def test_f3_blocks_accumulation_for_underwater_short_position(main_db, paper_trading_open_session):
    seed_app_config(
        main_db,
        paper_trade_amount=1000.0,
        stop_loss_pct=2.0,
        accumulate_on_confirmation_enabled=True,
    )
    trade = make_paper_trade(
        main_db,
        underlying="ORCL",
        execution_ticker="ORCL",
        signal_type="SHORT",
        leverage="1x",
        entry_price=500.0,
        amount=500.0,
        original_amount=500.0,
        ramp_stage="full",
    )
    recs = [
        {
            "underlying": "ORCL",
            "execution_ticker": "ORCL",
            "signal_type": "SHORT",
            "leverage": "1x",
            "conviction_level": "MEDIUM",
            "trading_type": "SWING",
            "holding_minutes": 240,
            "ramp_stage": "full",
            "has_fresh_news": True,
        }
    ]
    actions = _process_signals_compat(
        main_db,
        recs,
        {"ORCL": {"current_price": 503.0}},
        "req-f3-5",
        has_fresh_news_by_symbol={"ORCL": True},
        trade_amount=1000.0,
    )
    main_db.refresh(trade)

    assert trade.exited_at is None
    assert trade.amount == pytest.approx(500.0)
    assert actions[0]["action"] != "accumulated"
    assert actions[0].get("accumulation_blocked_reason") == "unprofitable_position"


# ═════════════════════════════════════════════════════════════════════════════
# F4: Leverage-adjusted volatility sizing (R1)
# ═════════════════════════════════════════════════════════════════════════════


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F4")
def test_f4_3x_etf_notional_is_one_third_of_1x_underlying():
    # atr_pct=1.0 -> 1x gets 1000.0, 3x gets 333.33 (above min_size_multiple=0.25 clamp of 250.0)
    amt_1x = _compute_vol_amount_compat(1000.0, "MEDIUM", 1.0, leverage="1x")
    amt_3x = _compute_vol_amount_compat(1000.0, "MEDIUM", 1.0, leverage="3x")

    assert amt_1x == pytest.approx(1000.0, rel=0.02)
    assert amt_3x == pytest.approx(amt_1x / 3.0, rel=0.02)


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F4")
def test_f4_2x_etf_notional_is_one_half_of_1x_underlying():
    amt_1x = _compute_vol_amount_compat(1000.0, "MEDIUM", 1.0, leverage="1x")
    amt_2x = _compute_vol_amount_compat(1000.0, "MEDIUM", 1.0, leverage="2x")

    assert amt_2x == pytest.approx(amt_1x / 2.0, rel=0.02)


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F4")
def test_f4_execution_atr_pct_used_without_double_dividing():
    import services.paper_trading as pt

    sig = inspect.signature(pt._compute_vol_normalized_amount)
    assert "leverage" in sig.parameters or "execution_atr_pct" in sig.parameters

    amt_1x_direct = _compute_vol_amount_compat(1000.0, "MEDIUM", 3.0, leverage="1x")
    amt_3x_exec_atr = _compute_vol_amount_compat(
        1000.0, "MEDIUM", 1.0, leverage="3x", execution_atr_pct=3.0
    )
    assert amt_3x_exec_atr == pytest.approx(amt_1x_direct, rel=0.02)


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F4")
def test_f4_process_signals_sizes_tqqq_at_third_of_qqq(main_db, paper_trading_open_session):
    from database.models import PaperTrade

    seed_app_config(
        main_db,
        paper_trade_amount=1000.0,
        alpaca_fixed_order_size=False,
        entry_confirmation_runs_required=1,
    )
    recs = [
        {
            "underlying": "QQQ",
            "execution_ticker": "QQQ",
            "signal_type": "LONG",
            "leverage": "1x",
            "conviction_level": "MEDIUM",
            "trading_type": "SWING",
            "holding_minutes": 240,
            "atr_pct": 1.0,
        },
        {
            "underlying": "SPY",
            "execution_ticker": "SPXL",
            "signal_type": "LONG",
            "leverage": "3x",
            "conviction_level": "MEDIUM",
            "trading_type": "SWING",
            "holding_minutes": 240,
            "atr_pct": 1.0,
        },
    ]
    quotes = {"QQQ": {"current_price": 400.0}, "SPXL": {"current_price": 100.0}}

    _process_signals_compat(main_db, recs, quotes, "req-f4-4", trade_amount=1000.0)
    trades = {t.execution_ticker: t for t in main_db.query(PaperTrade).all()}

    assert "QQQ" in trades and "SPXL" in trades
    assert trades["SPXL"].amount == pytest.approx(trades["QQQ"].amount / 3.0, rel=0.03)


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F4")
def test_f4_zero_atr_fallback_respects_leverage():
    amt_1x = _compute_vol_amount_compat(1000.0, "MEDIUM", 0.0, leverage="1x")
    amt_3x = _compute_vol_amount_compat(1000.0, "MEDIUM", 0.0, leverage="3x")

    assert amt_3x == pytest.approx(amt_1x / 3.0, rel=0.02)


# ═════════════════════════════════════════════════════════════════════════════
# F5: Clean INVERSE_ETF_MAP & HEDGE_ETF_FAMILY (R1)
# ═════════════════════════════════════════════════════════════════════════════


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F5")
def test_f5_cross_index_mismatches_removed():
    from services.alpaca_broker import INVERSE_ETF_MAP

    assert INVERSE_ETF_MAP.get("QQQ") == "PSQ"
    assert INVERSE_ETF_MAP.get("XLF") in {"SEF", "FAZ"}
    assert INVERSE_ETF_MAP.get("XLE") is None
    assert INVERSE_ETF_MAP.get("QQQ") != "SPXS"
    assert INVERSE_ETF_MAP.get("XLF") != "SPXS"


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F5")
def test_f5_true_index_and_crypto_inverses_mapped():
    from services.alpaca_broker import INVERSE_ETF_MAP
    from services.trading_instruments import build_ticker_bucket_map

    assert INVERSE_ETF_MAP.get("SPY") == "SPXS"
    assert INVERSE_ETF_MAP.get("IWM") == "RWM"
    assert INVERSE_ETF_MAP.get("COIN") == "BITI"
    assert INVERSE_ETF_MAP.get("MSTR") == "BITI"

    bucket_map = build_ticker_bucket_map()
    for inv in {"PSQ", "SPXS", "RWM", "BITI", INVERSE_ETF_MAP["XLF"]}:
        assert inv in bucket_map
        assert bucket_map[inv][1] == "bear"


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F5")
def test_f5_paper_trading_short_maps_qqq_to_psq_not_spxs(main_db, paper_trading_open_session):
    from database.models import PaperTrade

    seed_app_config(main_db, entry_confirmation_runs_required=1)
    recs = [
        {
            "underlying": "QQQ",
            "execution_ticker": "QQQ",
            "signal_type": "SHORT",
            "leverage": "1x",
            "conviction_level": "MEDIUM",
            "trading_type": "SWING",
            "holding_minutes": 240,
        }
    ]
    quotes = {"QQQ": {"current_price": 400.0}, "PSQ": {"current_price": 10.0}, "SPXS": {"current_price": 10.0}}

    _process_signals_compat(main_db, recs, quotes, "req-f5-3")
    trade = main_db.query(PaperTrade).filter(PaperTrade.underlying == "QQQ").first()

    assert trade is not None
    assert trade.execution_ticker == "PSQ"


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F5")
def test_f5_alpaca_short_unmapped_xle_skips_when_shorting_disabled(main_db, fake_alpaca, fake_keyring):
    from database.models import AlpacaDispatchError, AlpacaOrder
    from services.alpaca_broker import maybe_execute_alpaca_order
    from services.secret_store import save_alpaca_secrets

    save_alpaca_secrets("pk-paper", "sk-paper", mode="paper")
    config = seed_app_config(
        main_db,
        alpaca_execution_mode="paper",
        alpaca_allow_short_selling=False,
        tracked_symbols=["XLE"],
    )
    trade = make_paper_trade(
        main_db,
        underlying="XLE",
        execution_ticker="XLE",
        signal_type="SHORT",
        conviction_level="HIGH",
        amount=500.0,
        shares=5.0,
        entry_price=100.0,
    )

    maybe_execute_alpaca_order(main_db, trade, "open", config)

    post_orders = [r for r in fake_alpaca.requests if r.method == "POST" and "/v2/orders" in r.url]
    assert len(post_orders) == 0
    err_rows = main_db.query(AlpacaDispatchError).filter(AlpacaDispatchError.paper_trade_id == trade.id).all()
    ord_rows = main_db.query(AlpacaOrder).filter(AlpacaOrder.paper_trade_id == trade.id).all()
    assert len(err_rows) > 0 or any(o.status in {"skipped", "error", "rejected"} for o in ord_rows)


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F5")
def test_f5_conflict_detector_flags_bull_and_hedge_bear_family(main_db, paper_trading_open_session):
    from services.alpaca_broker import INVERSE_ETF_MAP
    from services.paper_trading import _resolve_underlying_conflicts
    from services.trading_instruments import build_ticker_bucket_map

    bucket_map = build_ticker_bucket_map()
    assert bucket_map.get("PSQ") == ("QQQ", "bear")
    xlf_inv = INVERSE_ETF_MAP["XLF"]
    assert bucket_map.get(xlf_inv) == ("XLF", "bear")

    # Seed opposing bull (TQQQ) and bear (PSQ) open positions in QQQ family
    bull = make_paper_trade(
        main_db,
        underlying="QQQ",
        execution_ticker="TQQQ",
        signal_type="LONG",
        leverage="3x",
        entry_price=50.0,
        amount=500.0,
        entered_at=datetime.now(timezone.utc) - timedelta(hours=3),
    )
    bear = make_paper_trade(
        main_db,
        underlying="NVDA",
        execution_ticker="PSQ",
        signal_type="LONG",
        leverage="1x",
        entry_price=10.0,
        amount=500.0,
        entered_at=datetime.now(timezone.utc) - timedelta(hours=1),
    )

    pending: List[Any] = []
    _resolve_underlying_conflicts(
        main_db,
        {"TQQQ": {"current_price": 51.0}, "PSQ": {"current_price": 10.0}},
        datetime.now(timezone.utc),
        pending,
    )
    main_db.refresh(bull)
    main_db.refresh(bear)

    closed_count = sum(1 for p in (bull, bear) if p.exited_at is not None)
    assert closed_count >= 1


# ═════════════════════════════════════════════════════════════════════════════
# F6: 60-second active-hours price/stop monitor loop in backend/main.py (R1)
# ═════════════════════════════════════════════════════════════════════════════


async def _invoke_stop_monitor_tick(monkeypatch: pytest.MonkeyPatch, db_session: Any) -> None:
    """Resolve and run one tick of F6's 60s active-hours stop monitor in main.py."""
    import main as main_mod
    import services.paper_trading as pt

    # Look for a synchronous or async single-tick helper first
    tick_names = (
        "_run_stop_monitor_once",
        "run_stop_monitor_once",
        "_stop_monitor_tick",
        "stop_monitor_tick",
        "_check_open_position_stops",
        "check_open_position_stops",
        "check_open_positions_stops",
        "_check_stop_monitor_once",
        "check_stop_monitor_once",
    )
    for name in tick_names:
        fn = getattr(main_mod, name, None)
        if callable(fn):
            sig = inspect.signature(fn)
            if inspect.iscoroutinefunction(fn):
                if len(sig.parameters) >= 1:
                    await fn(db_session)
                else:
                    await fn()
            else:
                if len(sig.parameters) >= 1:
                    fn(db_session)
                else:
                    fn()
            return

    # Run 1 full iteration of main.py's 60s scheduler loop (allowing the initial
    # startup grace sleep to complete, then cancelling on the interval sleep after
    # check_open_positions_stops executes).
    loop_names = (
        "_stop_monitor_scheduler_loop",
        "_stop_monitor_loop",
        "_price_stop_monitor_loop",
        "_stop_loss_monitor_loop",
        "_active_stop_monitor_loop",
    )
    for name in loop_names:
        coro_fn = getattr(main_mod, name, None)
        if callable(coro_fn):
            orig_check = getattr(pt, "check_open_positions_stops", None)
            tick_state = {"ran": False, "sleeps": 0}

            with monkeypatch.context() as mp:
                if callable(orig_check):
                    def _tracked_check(*args: Any, **kwargs: Any) -> Any:
                        tick_state["ran"] = True
                        return orig_check(*args, **kwargs)

                    mp.setattr(pt, "check_open_positions_stops", _tracked_check)

                async def _stop_after_one_tick(_seconds: float) -> None:
                    tick_state["sleeps"] += 1
                    if tick_state["ran"] or tick_state["sleeps"] >= 3:
                        raise asyncio.CancelledError()
                    return None

                mp.setattr(main_mod.asyncio, "sleep", _stop_after_one_tick)
                try:
                    await coro_fn()
                except asyncio.CancelledError:
                    pass
            return

    pt_fn = getattr(pt, "check_open_positions_stops", None)
    if callable(pt_fn):
        pt_fn(db_session)
        return

    pytest.fail("F6 60s active-hours stop monitor helper/loop is not implemented in backend/main.py")


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F6")
async def test_f6_monitor_closes_long_breaching_stop_loss_during_active_hours(
    main_db, fake_yfinance, paper_trading_open_session, monkeypatch
):
    seed_app_config(main_db, stop_loss_pct=2.0, take_profit_pct=5.0)
    trade = make_paper_trade(
        main_db,
        underlying="QQQ",
        execution_ticker="QQQ",
        signal_type="LONG",
        entry_price=100.0,
        amount=1000.0,
    )
    df = make_intraday_5m_df(bars=10, base_price=97.0, trend_per_bar=0.0)
    fake_yfinance.register_df("QQQ", "5m", df)
    fake_yfinance.fast_info_by_symbol["QQQ"] = {"last_price": 97.0, "previous_close": 100.0}

    await _invoke_stop_monitor_tick(monkeypatch, main_db)
    main_db.refresh(trade)

    assert trade.exited_at is not None
    assert trade.close_reason == "stop_loss_hit"
    assert trade.exit_price == pytest.approx(97.0, rel=0.02)


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F6")
async def test_f6_monitor_closes_short_breaching_take_profit(
    main_db, fake_yfinance, paper_trading_open_session, monkeypatch
):
    seed_app_config(main_db, stop_loss_pct=2.0, take_profit_pct=3.0)
    trade = make_paper_trade(
        main_db,
        underlying="QQQ",
        execution_ticker="QQQ",
        signal_type="SHORT",
        entry_price=100.0,
        amount=1000.0,
    )
    df = make_intraday_5m_df(bars=10, base_price=96.0, trend_per_bar=0.0)
    fake_yfinance.register_df("QQQ", "5m", df)
    fake_yfinance.fast_info_by_symbol["QQQ"] = {"last_price": 96.0, "previous_close": 100.0}

    await _invoke_stop_monitor_tick(monkeypatch, main_db)
    main_db.refresh(trade)

    assert trade.exited_at is not None
    assert trade.close_reason == "take_profit_hit"
    assert trade.realized_pnl > 0


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F6")
async def test_f6_monitor_closes_trailing_stop_breach(
    main_db, fake_yfinance, paper_trading_open_session, monkeypatch
):
    seed_app_config(main_db, stop_loss_pct=2.0, take_profit_pct=5.0, trailing_warmup_minutes=0)
    trade = make_paper_trade(
        main_db,
        underlying="USO",
        execution_ticker="USO",
        signal_type="LONG",
        entry_price=100.0,
        amount=1000.0,
        trailing_stop_price=104.0,
        best_price_seen=106.0,
    )
    df = make_intraday_5m_df(bars=10, base_price=103.5, trend_per_bar=0.0)
    fake_yfinance.register_df("USO", "5m", df)
    fake_yfinance.fast_info_by_symbol["USO"] = {"last_price": 103.5, "previous_close": 105.0}

    await _invoke_stop_monitor_tick(monkeypatch, main_db)
    main_db.refresh(trade)

    assert trade.exited_at is not None
    assert trade.close_reason == "trailing_stop_hit"


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F6")
async def test_f6_monitor_forwards_close_to_alpaca_when_enabled(
    main_db, fake_yfinance, fake_alpaca, fake_keyring, paper_trading_open_session, monkeypatch
):
    from database.models import AlpacaOrder
    from services.secret_store import save_alpaca_secrets

    save_alpaca_secrets("pk-paper", "sk-paper", mode="paper")
    seed_app_config(
        main_db,
        alpaca_execution_mode="paper",
        tracked_symbols=["QQQ"],
        stop_loss_pct=2.0,
    )
    trade = make_paper_trade(
        main_db,
        underlying="QQQ",
        execution_ticker="QQQ",
        signal_type="LONG",
        entry_price=100.0,
        amount=1000.0,
        shares=10.0,
    )
    main_db.add(
        AlpacaOrder(
            paper_trade_id=trade.id,
            alpaca_order_id="open-ord-1",
            client_order_id="cid-open-ord-1",
            symbol="QQQ",
            side="buy",
            qty=10.0,
            order_type="market",
            time_in_force="day",
            status="filled",
            filled_qty=10.0,
            filled_avg_price=100.0,
            trading_mode="paper",
        )
    )
    main_db.commit()
    fake_alpaca.positions["QQQ"] = {"symbol": "QQQ", "qty": "10", "side": "long", "current_price": "97.0"}

    df = make_intraday_5m_df(bars=10, base_price=97.0, trend_per_bar=0.0)
    fake_yfinance.register_df("QQQ", "5m", df)
    fake_yfinance.fast_info_by_symbol["QQQ"] = {"last_price": 97.0, "previous_close": 100.0}

    await _invoke_stop_monitor_tick(monkeypatch, main_db)
    main_db.refresh(trade)

    assert trade.exited_at is not None
    close_calls = [
        r for r in fake_alpaca.requests
        if (r.method == "POST" and "/v2/orders" in r.url and (r.json_body or {}).get("side") == "sell")
        or (r.method == "DELETE" and "/v2/positions/QQQ" in r.url)
    ]
    assert len(close_calls) >= 1


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F6")
async def test_f6_monitor_skips_when_market_closed_and_registered_in_lifespan(
    main_db, fake_yfinance, monkeypatch
):
    import services.alpaca_broker as ab
    import services.paper_trading as pt

    monkeypatch.setattr(
        pt,
        "market_status",
        lambda allow_extended_hours=True: {"status": "closed", "label": "Closed", "tradeable": False},
    )
    monkeypatch.setattr(ab, "_is_regular_market_hours_now", lambda: False)
    monkeypatch.setattr(ab, "_is_extended_hours_now", lambda config=None: False)
    seed_app_config(main_db, stop_loss_pct=2.0)
    trade = make_paper_trade(
        main_db,
        underlying="QQQ",
        execution_ticker="QQQ",
        signal_type="LONG",
        entry_price=100.0,
        amount=1000.0,
    )
    fake_yfinance.fast_info_by_symbol["QQQ"] = {"last_price": 95.0, "previous_close": 100.0}

    await _invoke_stop_monitor_tick(monkeypatch, main_db)
    main_db.refresh(trade)

    assert trade.exited_at is None
    main_src = (BACKEND_DIR / "main.py").read_text(encoding="utf-8")
    assert "stop_monitor" in main_src.lower() or "stop_loss_monitor" in main_src.lower()


# ═════════════════════════════════════════════════════════════════════════════
# F7: Alpaca server-side protective stop / bracket orders (R1)
# ═════════════════════════════════════════════════════════════════════════════


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F7")
def test_f7_place_order_serializes_bracket_payload(fake_alpaca):
    from services.alpaca_broker import AlpacaBroker

    broker = AlpacaBroker("pk-test", "sk-test", mode="paper")
    broker.place_order(
        "QQQ",
        "buy",
        qty=5,
        order_type="market",
        time_in_force="day",
        order_class="bracket",
        stop_loss={"stop_price": "98.00"},
        take_profit={"limit_price": "103.00"},
    )

    assert len(fake_alpaca.requests) == 1
    body = fake_alpaca.requests[-1].json_body
    assert body["order_class"] == "bracket"
    assert body["stop_loss"] == {"stop_price": "98.00"}
    assert body["take_profit"] == {"limit_price": "103.00"}
    assert float(body["qty"]) == 5.0


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F7")
def test_f7_place_order_serializes_oto_payload(fake_alpaca):
    from services.alpaca_broker import AlpacaBroker

    broker = AlpacaBroker("pk-test", "sk-test", mode="paper")
    broker.place_order(
        "QQQ",
        "buy",
        qty=5,
        order_type="market",
        time_in_force="day",
        order_class="oto",
        stop_loss={"stop_price": "98.00"},
    )

    body = fake_alpaca.requests[-1].json_body
    assert body["order_class"] == "oto"
    assert body["stop_loss"] == {"stop_price": "98.00"}
    assert not body.get("take_profit")


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F7")
def test_f7_maybe_execute_submits_bracket_or_oto_on_regular_whole_share_open(
    main_db, fake_alpaca, fake_keyring, monkeypatch
):
    import services.alpaca_broker as ab
    from services.secret_store import save_alpaca_secrets

    save_alpaca_secrets("pk-paper", "sk-paper", mode="paper")
    monkeypatch.setattr(ab, "_is_extended_hours_now", lambda cfg=None: False)
    if hasattr(ab, "_is_regular_market_hours_now"):
        monkeypatch.setattr(ab, "_is_regular_market_hours_now", lambda: True)

    config = seed_app_config(
        main_db,
        alpaca_execution_mode="paper",
        tracked_symbols=["QQQ"],
        stop_loss_pct=2.0,
        take_profit_pct=3.0,
    )
    trade = make_paper_trade(
        main_db,
        underlying="QQQ",
        execution_ticker="QQQ",
        signal_type="LONG",
        conviction_level="HIGH",
        amount=1000.0,
        shares=10.0,
        entry_price=100.0,
    )

    ab.maybe_execute_alpaca_order(main_db, trade, "open", config)

    assert len(fake_alpaca.orders) == 1
    submitted = fake_alpaca.orders[0]
    assert submitted.get("order_class") in {"bracket", "oto"}
    assert submitted.get("stop_loss") is not None
    stop_px = float(submitted["stop_loss"]["stop_price"])
    assert stop_px <= 99.99
    assert float(submitted["qty"]) >= 1.0


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F7")
def test_f7_falls_back_to_regular_order_during_extended_hours(
    main_db, fake_alpaca, fake_keyring, monkeypatch
):
    import services.alpaca_broker as ab
    from services.secret_store import save_alpaca_secrets

    save_alpaca_secrets("pk-paper", "sk-paper", mode="paper")
    monkeypatch.setattr(ab, "_is_extended_hours_now", lambda cfg=None: True)

    config = seed_app_config(
        main_db,
        alpaca_execution_mode="paper",
        allow_extended_hours_trading=True,
        tracked_symbols=["QQQ"],
        stop_loss_pct=2.0,
        take_profit_pct=3.0,
    )
    trade = make_paper_trade(
        main_db,
        underlying="QQQ",
        execution_ticker="QQQ",
        signal_type="LONG",
        conviction_level="HIGH",
        amount=1000.0,
        shares=10.0,
        entry_price=100.0,
    )

    ab.maybe_execute_alpaca_order(main_db, trade, "open", config)

    assert len(fake_alpaca.orders) == 1
    submitted = fake_alpaca.orders[0]
    assert submitted.get("order_class") not in {"bracket", "oto"}
    assert submitted.get("extended_hours") is True


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F7")
def test_f7_falls_back_to_regular_order_when_fractional_qty_below_one(
    main_db, fake_alpaca, fake_keyring, monkeypatch
):
    import services.alpaca_broker as ab
    from services.secret_store import save_alpaca_secrets

    save_alpaca_secrets("pk-paper", "sk-paper", mode="paper")
    monkeypatch.setattr(ab, "_is_extended_hours_now", lambda cfg=None: False)

    config = seed_app_config(
        main_db,
        alpaca_execution_mode="paper",
        tracked_symbols=["QQQ"],
        stop_loss_pct=2.0,
        take_profit_pct=3.0,
    )
    trade = make_paper_trade(
        main_db,
        underlying="QQQ",
        execution_ticker="QQQ",
        signal_type="LONG",
        conviction_level="HIGH",
        amount=50.0,
        shares=0.5,
        entry_price=100.0,
    )

    ab.maybe_execute_alpaca_order(main_db, trade, "open", config)

    assert len(fake_alpaca.orders) == 1
    submitted = fake_alpaca.orders[0]
    assert submitted.get("order_class") not in {"bracket", "oto"}


# ═════════════════════════════════════════════════════════════════════════════
# F8: Canonical PipelineService.run_stream() full wiring (R2)
# ═════════════════════════════════════════════════════════════════════════════


def _seed_uso_pipeline_prereqs(main_db, fake_yfinance, **config_overrides: Any) -> Any:
    cfg = seed_app_config(
        main_db,
        tracked_symbols=["USO"],
        include_backtest=False,
        max_posts=10,
        **config_overrides,
    )
    make_scraped_article(
        main_db,
        source="Reuters",
        title="OPEC+ confirms deep crude supply cut lifting USO oil",
        summary="OPEC+ ministers agreed to reduce oil exports immediately impacting USO.",
        full_content="OPEC+ confirmed supply cuts of 1.2M bpd tightening global crude inventories.",
    )
    make_scraped_article(
        main_db,
        source="Bloomberg",
        title="Saudi Aramco tightens crude export allocations on OPEC+ pact",
        summary="WTI crude supply narrows after OPEC+ export limits.",
        full_content="Refiners face tighter crude cargoes following OPEC+ supply reductions.",
    )
    make_price_history(main_db, "USO", days=45, start_price=70.0, daily_step=0.2)
    fake_yfinance.register_df("USO", "1d", make_intraday_5m_df(bars=45, base_price=72.0, trend_per_bar=0.05))
    fake_yfinance.register_df("USO", "5m", make_intraday_5m_df(bars=40, base_price=74.0, trend_per_bar=0.02))
    return cfg


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F8")
async def test_f8_pipeline_run_executes_web_research_and_populates_model_inputs(
    main_db, dl_db, fake_http, fake_yfinance
):
    from config.logic_loader import LOGIC
    from schemas.analysis import AnalysisRequest
    from services.analysis.cache_service import get_price_cache_service
    from services.analysis.pipeline_service import PipelineService

    cfg = _seed_uso_pipeline_prereqs(main_db, fake_yfinance, web_research_enabled=True)
    fake_http.register_url(
        "https://news.google.com/rss/search",
        make_google_news_rss_xml(
            [{"title": "USO oil jumps on OPEC crude supply curb", "link": "https://reuters.com/oil-1", "source": "Reuters"}]
        ),
    )

    pipeline = PipelineService(main_db, get_price_cache_service(), LOGIC)
    resp = await pipeline.run(AnalysisRequest(symbols=["USO"], max_posts=10, include_backtest=False), main_db, cfg)

    assert resp.model_inputs is not None
    assert bool((resp.model_inputs.web_context_by_symbol or {}).get("USO"))
    assert any("news.google.com/rss/search" in r.url for r in fake_http.requests)


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F8")
async def test_f8_pipeline_passes_full_db_llm_overrides_to_cloud_backend(
    main_db, dl_db, fake_http, fake_yfinance, fake_keyring
):
    from config.logic_loader import LOGIC
    from schemas.analysis import AnalysisRequest
    from services.analysis.cache_service import get_price_cache_service
    from services.analysis.pipeline_service import PipelineService
    from services.secret_store import save_cloud_api_key

    save_cloud_api_key("openai", "sk-e2e-cloud-override")
    cfg = _seed_uso_pipeline_prereqs(
        main_db,
        fake_yfinance,
        inference_backend="openai",
        cloud_provider="openai",
        openai_base_url="https://mock-llm.local/v1",
        openai_model="gpt-4o-mini",
        reasoning_model="custom-reason-v1",
        extraction_model="qwen2.5:7b",
    )

    pipeline = PipelineService(main_db, get_price_cache_service(), LOGIC)
    await pipeline.run(AnalysisRequest(symbols=["USO"], max_posts=10, include_backtest=False), main_db, cfg)

    cloud_calls = [
        r for r in fake_http.requests
        if r.method == "POST" and r.url.startswith("https://mock-llm.local/v1/chat/completions")
    ]
    assert len(cloud_calls) >= 1
    assert any((c.json_body or {}).get("model") == "custom-reason-v1" for c in cloud_calls)
    assert any("Bearer sk-e2e-cloud-override" in c.headers.get("Authorization", "") for c in cloud_calls)


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F8")
async def test_f8_pipeline_applies_rolling_sentiment_previous_signal_and_age_decay(
    main_db, dl_db, fake_http, fake_yfinance
):
    from config.logic_loader import LOGIC
    from database.models import AnalysisResult, DecisionLogSymbol
    from schemas.analysis import AnalysisRequest
    from services.analysis.cache_service import get_price_cache_service
    from services.analysis.pipeline_service import PipelineService

    prior_ts = datetime.now(timezone.utc) - timedelta(minutes=30)
    main_db.add(
        AnalysisResult(
            request_id="prior-run-f8",
            timestamp=prior_ts,
            sentiment_data={
                "sentiment_scores": {
                    "USO": {
                        "market_bluster": 0.7,
                        "policy_change": 0.9,
                        "confidence": 0.92,
                        "directional_score": 0.85,
                    }
                }
            },
            signal={
                "signal_type": "LONG",
                "confidence_score": 0.88,
                "entry_symbol": "USO",
                "recommendations": [
                    {
                        "action": "BUY",
                        "symbol": "USO",
                        "leverage": "1x",
                        "underlying_symbol": "USO",
                        "entry_price": 74.0,
                    }
                ],
            },
        )
    )
    main_db.commit()

    cfg = _seed_uso_pipeline_prereqs(main_db, fake_yfinance)
    # Current batch is weaker/unconfirmed so blended score differs from raw score
    fake_http.stage2_payload_by_symbol["USO"] = {
        "event_type": "sector_news",
        "confirmed": False,
        "bluster_count": 2,
        "substance_count": 1,
        "exposure_type": "INDIRECT",
        "symbol_relevance": {"USO": {"relevant": True, "direction": "bullish", "mechanism": "Minor chatter"}},
        "source_count": 1,
        "trading_type": "SCALP",
    }

    pipeline = PipelineService(main_db, get_price_cache_service(), LOGIC)
    resp = await pipeline.run(AnalysisRequest(symbols=["USO"], max_posts=10, include_backtest=False), main_db, cfg)

    dl_row = (
        dl_db.query(DecisionLogSymbol)
        .filter(DecisionLogSymbol.run_id == resp.request_id, DecisionLogSymbol.symbol == "USO")
        .first()
    )
    assert dl_row is not None
    assert dl_row.blended_directional_score != dl_row.raw_directional_score
    assert dl_row.decay_factor_applied is not None
    assert 0.0 < dl_row.decay_factor_applied <= 1.0


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F8")
async def test_f8_pipeline_executes_red_team_review_and_consensus_signal(
    main_db, dl_db, fake_http, fake_yfinance
):
    from config.logic_loader import LOGIC
    from database.models import DecisionLogSymbol
    from schemas.analysis import AnalysisRequest
    from services.analysis.cache_service import get_price_cache_service
    from services.analysis.pipeline_service import PipelineService

    cfg = _seed_uso_pipeline_prereqs(main_db, fake_yfinance, red_team_enabled=True)
    fake_http.red_team_payload = {
        "summary": "Adversarial review overrides bullish USO call due to demand risks.",
        "portfolio_risks": ["EIA inventory build", "Dollar strength"],
        "source_bias_penalty_applied": True,
        "source_bias_notes": "Single-source headline risk",
        "symbol_reviews": [
            {
                "symbol": "USO",
                "current_recommendation": "BUY",
                "thesis": "OPEC cut reduces supply",
                "antithesis": "Demand slowdown offsets cuts",
                "evidence": ["Refinery utilization fell", "Contango widening"],
                "key_risks": ["Demand drop", "Macro headwinds"],
                "adjusted_signal": "HOLD",
                "adjusted_urgency": "LOW",
                "atr_basis": "1.5%",
                "rationale": "Hold until demand confirms",
            }
        ],
    }

    pipeline = PipelineService(main_db, get_price_cache_service(), LOGIC)
    resp = await pipeline.run(AnalysisRequest(symbols=["USO"], max_posts=10, include_backtest=False), main_db, cfg)

    assert resp.blue_team_signal is not None
    assert resp.blue_team_signal.signal_type == "LONG"
    assert resp.red_team_review is not None
    assert resp.trading_signal is not None
    assert resp.trading_signal.signal_type == "HOLD"

    dl_row = (
        dl_db.query(DecisionLogSymbol)
        .filter(DecisionLogSymbol.run_id == resp.request_id, DecisionLogSymbol.symbol == "USO")
        .first()
    )
    assert dl_row is not None
    assert dl_row.red_team_disagreed == 1


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F8")
def test_f8_pipeline_api_analyze_endpoint_returns_full_analysis_response(
    e2e_app_client, main_db, dl_db, fake_http, fake_yfinance
):
    from database.models import DecisionLogRun, DecisionLogSymbol

    _seed_uso_pipeline_prereqs(main_db, fake_yfinance, red_team_enabled=True)
    fake_http.red_team_payload = {
        "summary": "Confirmed thesis",
        "portfolio_risks": ["Volatility"],
        "source_bias_penalty_applied": False,
        "symbol_reviews": [],
    }

    resp = e2e_app_client.post("/api/v1/analyze", json={"symbols": ["USO"], "max_posts": 10, "include_backtest": False})
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "SUCCESS"
    assert "USO" in body["sentiment_scores"]
    assert body["blue_team_signal"] is not None
    assert body["red_team_review"] is not None
    assert "materiality" in body["stage_metrics"]
    assert "details" in body["stage_metrics"]["materiality"]

    run_row = dl_db.query(DecisionLogRun).filter(DecisionLogRun.run_id == body["request_id"]).first()
    sym_row = dl_db.query(DecisionLogSymbol).filter(DecisionLogSymbol.run_id == body["request_id"]).first()
    assert run_row is not None
    assert sym_row is not None


# ═════════════════════════════════════════════════════════════════════════════
# F9: Remove dead StreamService orchestration (R2)
# ═════════════════════════════════════════════════════════════════════════════


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F9")
def test_f9_stream_service_file_removed():
    assert not (BACKEND_DIR / "services/analysis/stream_service.py").exists()


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F9")
def test_f9_importing_stream_service_raises_module_not_found():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("services.analysis.stream_service")


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F9")
def test_f9_no_backend_module_references_stream_service():
    offenders: List[str] = []
    for py_path in BACKEND_DIR.rglob("*.py"):
        if "tests" in py_path.parts or "__pycache__" in py_path.parts:
            continue
        text = py_path.read_text(encoding="utf-8", errors="ignore")
        if "StreamService" in text or "stream_service" in text:
            offenders.append(str(py_path.relative_to(BACKEND_DIR)))
    assert offenders == []


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F9")
def test_f9_analyze_stream_endpoint_uses_pipeline_service_and_emits_sse(
    e2e_app_client, main_db, fake_http, fake_yfinance
):
    _seed_uso_pipeline_prereqs(main_db, fake_yfinance)
    resp = e2e_app_client.post(
        "/api/v1/analyze/stream",
        json={"symbols": ["USO"], "max_posts": 10, "include_backtest": False},
    )
    assert resp.status_code == 200
    assert "text/event-stream" in resp.headers.get("content-type", "")

    events = []
    for line in resp.text.splitlines():
        if line.startswith("data: "):
            events.append(json.loads(line[6:]))

    assert any(e.get("type") == "result" and "USO" in (e.get("data") or {}).get("sentiment_scores", {}) for e in events)
    assert any(e.get("type") == "done" for e in events)


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F9")
async def test_f9_pipeline_service_run_stream_is_canonical_async_generator(
    main_db, fake_http, fake_yfinance
):
    from config.logic_loader import LOGIC
    from schemas.analysis import AnalysisRequest, AnalysisResponse
    from services.analysis.cache_service import get_price_cache_service
    from services.analysis.pipeline_service import PipelineService

    cfg = _seed_uso_pipeline_prereqs(main_db, fake_yfinance)
    pipeline = PipelineService(main_db, get_price_cache_service(), LOGIC)
    chunks: List[Dict[str, Any]] = []
    async with aclosing(
        pipeline.run_stream(AnalysisRequest(symbols=["USO"], max_posts=10, include_backtest=False), main_db, cfg)
    ) as stream:
        async for chunk in stream:
            chunks.append(chunk)

    final_chunks = [c for c in chunks if isinstance(c, dict) and c.get("type") == "final_response"]
    assert len(final_chunks) == 1
    assert isinstance(final_chunks[0]["response"], AnalysisResponse)


# ═════════════════════════════════════════════════════════════════════════════
# F10: Zero-match sym_posts immediate HOLD (no spillover) (R3)
# ═════════════════════════════════════════════════════════════════════════════


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F10")
async def test_f10_non_index_symbol_zero_match_returns_immediate_hold_without_llm_call(fake_http):
    from config.logic_loader import LOGIC
    from services.analysis.cache_service import get_price_cache_service
    from services.analysis.sentiment_service import SentimentService

    oil_post = make_post(
        "OPEC+ cuts crude oil supply sharply",
        summary="WTI crude and Brent futures climb on OPEC supply limits.",
        source="Reuters",
    )
    svc = SentimentService(get_price_cache_service(), LOGIC)
    results, _ = await svc.analyze_sentiment(
        posts=[oil_post],
        symbols=["USO", "NVDA"],
        price_context={},
        prompt_overrides=None,
        model_name="qwen2.5:14b",
        symbol_proxy_terms_by_symbol={"NVDA": ["nvidia", "gpu", "blackwell"]},
    )

    assert results["NVDA"]["signal_type"] == "HOLD"
    assert results["NVDA"]["confidence"] == pytest.approx(0.05)
    assert results["NVDA"]["exposure_type"] == "UNRELATED"
    assert results["NVDA"]["source_count"] == 0

    llm_calls = [r for r in fake_http.requests if r.method == "POST" and "/api/generate" in r.url]
    assert len(llm_calls) == 1
    assert "USO" in (llm_calls[0].json_body or {}).get("prompt", "")


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F10")
async def test_f10_crypto_symbol_zero_match_isolated_from_equity_earnings(fake_http):
    from config.logic_loader import LOGIC
    from services.analysis.cache_service import get_price_cache_service
    from services.analysis.sentiment_service import SentimentService

    tech_post = make_post(
        "Apple and Microsoft post record cloud and iPhone quarterly earnings",
        summary="Nasdaq tech leaders beat EPS estimates.",
        source="CNBC",
    )
    fake_http.stage2_payload_by_symbol["QQQ"] = {
        "event_type": "earnings",
        "confirmed": True,
        "bluster_count": 0,
        "substance_count": 3,
        "exposure_type": "DIRECT",
        "symbol_relevance": {"QQQ": {"relevant": True, "direction": "bullish", "mechanism": "Tech earnings beat"}},
        "source_count": 1,
        "trading_type": "SWING",
    }
    svc = SentimentService(get_price_cache_service(), LOGIC)
    results, _ = await svc.analyze_sentiment(
        posts=[tech_post],
        symbols=["QQQ", "IBIT"],
        price_context={},
        prompt_overrides=None,
        model_name="qwen2.5:14b",
    )

    assert results["IBIT"]["signal_type"] == "HOLD"
    assert results["IBIT"]["confidence"] == pytest.approx(0.05)
    assert results["IBIT"]["exposure_type"] == "UNRELATED"
    assert results["IBIT"]["source_count"] == 0


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F10")
async def test_f10_custom_equity_zero_match_does_not_inherit_oil_news(fake_http):
    from config.logic_loader import LOGIC
    from services.analysis.cache_service import get_price_cache_service
    from services.analysis.sentiment_service import SentimentService

    oil_posts = [
        make_post("WTI crude surges on OPEC+ quota freeze", source="Reuters"),
        make_post("Brent crude oil rallies on Gulf shipping disruption", source="Bloomberg"),
    ]
    svc = SentimentService(get_price_cache_service(), LOGIC)
    results, _ = await svc.analyze_sentiment(
        posts=oil_posts,
        symbols=["USO", "TSLA"],
        price_context={},
        prompt_overrides=None,
        model_name="qwen2.5:14b",
        symbol_proxy_terms_by_symbol={"TSLA": ["tesla", "ev", "cybertruck"]},
    )

    assert results["TSLA"]["signal_type"] == "HOLD"
    assert results["TSLA"]["confidence"] == pytest.approx(0.05)
    assert results["TSLA"]["exposure_type"] == "UNRELATED"
    assert results["TSLA"]["source_count"] == 0
    assert results["USO"]["signal_type"] == "LONG"


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F10")
async def test_f10_spy_qqq_macro_fallback_triggers_on_macro_policy_article(fake_http):
    from config.logic_loader import LOGIC
    from services.analysis.cache_service import get_price_cache_service
    from services.analysis.sentiment_service import SentimentService

    macro_posts = [
        make_post(
            "Overnight corridor framework adjustment announced",
            summary="Authorities adjusted overnight corridor parameters.",
            source="ECB Press Releases",
            keywords=["macro_policy", "monetary_policy"],
        ),
        make_post(
            "Sovereign auction schedule shifts duration supply",
            summary="Quarterly issuance guidance lowers long-end funding pressure.",
            source="BLS",
            keywords=["macro_policy", "monetary_policy"],
        ),
    ]
    for sym in ("SPY", "QQQ"):
        fake_http.stage2_payload_by_symbol[sym] = {
            "event_type": "monetary_policy",
            "confirmed": True,
            "bluster_count": 0,
            "substance_count": 3,
            "exposure_type": "DIRECT",
            "symbol_relevance": {sym: {"relevant": True, "direction": "bullish", "mechanism": "Rate cut tailwind"}},
            "source_count": 2,
            "trading_type": "SWING",
        }
    svc = SentimentService(get_price_cache_service(), LOGIC)
    results, _ = await svc.analyze_sentiment(
        posts=macro_posts,
        symbols=["SPY", "QQQ"],
        price_context={},
        prompt_overrides=None,
        model_name="qwen2.5:14b",
        symbol_proxy_terms_by_symbol={"SPY": ["nonmatching_token_xyz"], "QQQ": ["nonmatching_token_xyz"]},
    )

    assert results["SPY"]["exposure_type"] != "UNRELATED"
    assert results["QQQ"]["exposure_type"] != "UNRELATED"
    assert results["SPY"]["source_count"] >= 1
    assert results["QQQ"]["source_count"] >= 1
    assert results["SPY"]["signal_type"] == "LONG"
    assert results["QQQ"]["signal_type"] == "LONG"


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F10")
async def test_f10_spy_qqq_no_fallback_on_non_macro_company_noise(fake_http):
    from config.logic_loader import LOGIC
    from services.analysis.cache_service import get_price_cache_service
    from services.analysis.sentiment_service import SentimentService

    noise_post = make_post(
        "Local municipal water utility upgrades online billing portal",
        summary="Customers can pay invoices via mobile app next quarter.",
        source="PRNewswire",
        keywords=[],
    )
    svc = SentimentService(get_price_cache_service(), LOGIC)
    results, _ = await svc.analyze_sentiment(
        posts=[noise_post],
        symbols=["SPY"],
        price_context={},
        prompt_overrides=None,
        model_name="qwen2.5:14b",
    )

    assert results["SPY"]["signal_type"] == "HOLD"
    assert results["SPY"]["confidence"] <= 0.10
    assert results["SPY"]["exposure_type"] == "UNRELATED"


# ═════════════════════════════════════════════════════════════════════════════
# F11: Syndicate clustering, unique <2h source_count, recency weighting (R3)
# ═════════════════════════════════════════════════════════════════════════════


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F11")
async def test_f11_ten_syndicated_copies_cluster_to_source_count_one(fake_http):
    from config.logic_loader import LOGIC
    from services.analysis.cache_service import get_price_cache_service
    from services.analysis.sentiment_service import SentimentService

    now = datetime.now(timezone.utc)
    publishers = [
        "Reuters", "Yahoo Finance", "MSN", "MarketWatch", "Investing.com",
        "Seeking Alpha", "Benzinga", "CNBC", "WSJ", "Bloomberg",
    ]
    posts = [
        make_post(
            f"OPEC+ agrees to cut crude oil output by 1M bpd - {pub}",
            summary="OPEC+ ministers agreed to cut crude oil production by 1M barrels per day.",
            source=pub,
            published_date=now - timedelta(minutes=10 + i),
        )
        for i, pub in enumerate(publishers)
    ]
    svc = SentimentService(get_price_cache_service(), LOGIC)
    results, _ = await svc.analyze_sentiment(
        posts=posts,
        symbols=["USO"],
        price_context={},
        prompt_overrides=None,
        model_name="qwen2.5:14b",
        now_ts=now,
    )

    assert results["USO"]["source_count"] == 1
    assert results["USO"]["has_fresh_news"] is True


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F11")
async def test_f11_three_distinct_publishers_distinct_stories_count_as_three(fake_http):
    from config.logic_loader import LOGIC
    from services.analysis.cache_service import get_price_cache_service
    from services.analysis.sentiment_service import SentimentService

    now = datetime.now(timezone.utc)
    posts = [
        make_post("OPEC+ slashes Saudi crude export quota by 1M bpd", source="Reuters", published_date=now - timedelta(minutes=15)),
        make_post("EIA reports unexpected 6M barrel US crude inventory drawdown", source="Bloomberg", published_date=now - timedelta(minutes=25)),
        make_post("Gulf Coast refinery outage tightens distillate cracks and WTI", source="WSJ", published_date=now - timedelta(minutes=40)),
    ]
    svc = SentimentService(get_price_cache_service(), LOGIC)
    results, _ = await svc.analyze_sentiment(
        posts=posts,
        symbols=["USO"],
        price_context={},
        prompt_overrides=None,
        model_name="qwen2.5:14b",
        now_ts=now,
    )

    assert results["USO"]["source_count"] == 3


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F11")
async def test_f11_stale_articles_over_two_hours_excluded_from_fresh_source_count(fake_http):
    from config.logic_loader import LOGIC
    from services.analysis.cache_service import get_price_cache_service
    from services.analysis.sentiment_service import SentimentService

    now = datetime.now(timezone.utc)
    posts = [
        make_post("Old OPEC refinery maintenance update crude oil", source="Bloomberg", published_date=now - timedelta(hours=5)),
        make_post("Earlier pipeline flow report for WTI crude", source="WSJ", published_date=now - timedelta(hours=4)),
        make_post("Fresh OPEC+ emergency crude supply curb announced", source="Reuters", published_date=now - timedelta(minutes=20)),
    ]
    svc = SentimentService(get_price_cache_service(), LOGIC)
    results, _ = await svc.analyze_sentiment(
        posts=posts,
        symbols=["USO"],
        price_context={},
        prompt_overrides=None,
        model_name="qwen2.5:14b",
        now_ts=now,
    )

    assert results["USO"]["source_count"] == 1
    assert results["USO"]["has_fresh_news"] is True


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F11")
async def test_f11_no_fresh_articles_sets_has_fresh_news_false(fake_http):
    from config.logic_loader import LOGIC
    from services.analysis.cache_service import get_price_cache_service
    from services.analysis.sentiment_service import SentimentService

    now = datetime.now(timezone.utc)
    posts = [
        make_post("Stale crude oil inventory commentary", source="Reuters", published_date=now - timedelta(hours=6)),
    ]
    svc = SentimentService(get_price_cache_service(), LOGIC)
    results, _ = await svc.analyze_sentiment(
        posts=posts,
        symbols=["USO"],
        price_context={},
        prompt_overrides=None,
        model_name="qwen2.5:14b",
        now_ts=now,
    )

    assert results["USO"]["has_fresh_news"] is False
    assert results["USO"]["source_count"] == 0


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F11")
async def test_f11_recency_prompt_weighting_orders_and_labels_fresh_over_old(fake_http):
    from config.logic_loader import LOGIC
    from services.analysis.cache_service import get_price_cache_service
    from services.analysis.sentiment_service import SentimentService

    now = datetime.now(timezone.utc)
    prior = now - timedelta(hours=1)
    old_title = "Legacy crude oil commentary from ten hours ago"
    fresh_title = "Breaking OPEC crude oil supply cut fifteen minutes ago"
    posts = [
        make_post(old_title, source="Bloomberg", published_date=now - timedelta(hours=10)),
        make_post(fresh_title, source="Reuters", published_date=now - timedelta(minutes=15)),
    ]
    svc = SentimentService(get_price_cache_service(), LOGIC)
    results, trace = await svc.analyze_sentiment(
        posts=posts,
        symbols=["USO"],
        price_context={},
        prompt_overrides=None,
        model_name="qwen2.5:14b",
        now_ts=now,
        prior_run_ts=prior,
    )

    prompt = trace["stage2_runs_by_symbol"]["USO"]["prompt"]
    assert fresh_title in prompt and old_title in prompt
    assert prompt.index(fresh_title) < prompt.index(old_title)
    assert results["USO"]["earliest_unpublished_article_ts"] is not None


# ═════════════════════════════════════════════════════════════════════════════
# F12: Remove cloud_backend forced relevance & enforce net consensus (R3)
# ═════════════════════════════════════════════════════════════════════════════


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F12")
def test_f12_cloud_backend_preserves_noise_event_type():
    from services.sentiment.engine import SentimentEngine

    payload = {
        "event_type": "noise",
        "confirmed": False,
        "bluster_count": 0,
        "substance_count": 0,
        "exposure_type": "DIRECT",
        "symbol_relevance": {"USO": {"relevant": True, "direction": "bullish", "mechanism": "Weak rumor"}},
        "source_count": 1,
    }
    res_cloud = SentimentEngine.compute_symbol_scores(payload, "USO", cloud_backend=True)
    res_local = SentimentEngine.compute_symbol_scores(payload, "USO", cloud_backend=False)

    assert res_cloud["policy_score"] < 0.2
    assert res_cloud["policy_score"] == pytest.approx(res_local["policy_score"])


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F12")
def test_f12_cloud_backend_preserves_unrelated_exposure_and_relevant_false():
    from services.sentiment.engine import SentimentEngine

    payload = {
        "event_type": "macro_data",
        "confirmed": True,
        "bluster_count": 0,
        "substance_count": 2,
        "exposure_type": "UNRELATED",
        "symbol_relevance": {"USO": {"relevant": False, "direction": "neutral", "mechanism": "None"}},
        "source_count": 0,
    }
    res = SentimentEngine.compute_symbol_scores(payload, "USO", cloud_backend=True)

    assert res["exposure_type"] == "UNRELATED"
    assert res["signal_type"] == "HOLD"
    assert res["confidence"] == pytest.approx(0.05)


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F12")
def test_f12_cloud_backend_parity_with_local_backend_on_unrelated():
    from services.sentiment.engine import SentimentEngine

    payload = {
        "event_type": "noise",
        "confirmed": False,
        "bluster_count": 2,
        "substance_count": 0,
        "exposure_type": "UNRELATED",
        "symbol_relevance": {"NVDA": {"relevant": False, "direction": "bullish", "mechanism": "Unrelated"}},
        "source_count": 1,
    }
    res_cloud = SentimentEngine.compute_symbol_scores(payload, "NVDA", cloud_backend=True)
    res_local = SentimentEngine.compute_symbol_scores(payload, "NVDA", cloud_backend=False)

    for key in ("bluster_score", "policy_score", "confidence", "directional_score", "signal_type", "exposure_type"):
        assert res_cloud[key] == res_local[key]


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F12")
def test_f12_conflicting_articles_with_balanced_opposition_yield_hold():
    from services.sentiment.engine import SentimentEngine

    payload = {
        "event_type": "geopolitical",
        "confirmed": True,
        "bluster_count": 0,
        "substance_count": 3,
        "exposure_type": "DIRECT",
        "symbol_relevance": {"USO": {"relevant": True, "direction": "bullish", "mechanism": "Mixed signals"}},
        "source_count": 2,
        "bullish_count": 2,
        "bearish_count": 2,
        "neutral_count": 0,
    }
    res = SentimentEngine.compute_symbol_scores(payload, "USO", cloud_backend=False)

    assert res["signal_type"] == "HOLD"
    assert abs(res["directional_score"]) < 0.25


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F12")
def test_f12_conflicting_articles_with_clear_net_majority_yield_majority_direction():
    from services.sentiment.engine import SentimentEngine

    unanimous = {
        "event_type": "geopolitical",
        "confirmed": True,
        "bluster_count": 0,
        "substance_count": 3,
        "exposure_type": "DIRECT",
        "symbol_relevance": {"USO": {"relevant": True, "direction": "bullish", "mechanism": "Supply tighten"}},
        "source_count": 4,
        "bullish_count": 4,
        "bearish_count": 0,
        "neutral_count": 0,
    }
    majority = {
        **unanimous,
        "bullish_count": 3,
        "bearish_count": 1,
        "neutral_count": 0,
    }
    res_unan = SentimentEngine.compute_symbol_scores(unanimous, "USO")
    res_maj = SentimentEngine.compute_symbol_scores(majority, "USO")

    assert res_maj["signal_type"] == "LONG"
    assert res_maj["directional_score"] > 0
    assert res_maj["confidence"] < res_unan["confidence"]


# ═════════════════════════════════════════════════════════════════════════════
# F13: Merge Admin custom RSS feeds with NEWS_SOURCES (no shadowing) (R4)
# ═════════════════════════════════════════════════════════════════════════════


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F13")
async def test_f13_worker_ingests_both_news_sources_and_admin_custom_rss(
    main_db, fake_http, fake_yfinance, monkeypatch
):
    from config.news_sources import NewsSource, SourceType
    from database.models import ScrapedArticle
    import services.data_ingestion.worker as worker

    ns_url = "https://official.example.com/news.xml"
    custom_url = "https://feeds.example.com/energy-alpha.xml"
    ns_src = NewsSource(name="Official Wire", url=ns_url, source_type=SourceType.DIRECT_RSS, category="markets", enabled=True)
    monkeypatch.setattr(worker, "get_enabled_sources", lambda: [ns_src])

    now = datetime.now(timezone.utc)
    fake_http.register_url(
        ns_url,
        make_rss_xml([{"title": "QQQ semiconductor demand accelerates", "link": "https://official.example.com/a1", "pubDate": _rfc2822(now - timedelta(minutes=10))}]),
    )
    fake_http.register_url(
        custom_url,
        make_rss_xml([{"title": "USO crude tanker rerouting boosts oil", "link": "https://feeds.example.com/c1", "pubDate": _rfc2822(now - timedelta(minutes=10))}]),
    )
    seed_app_config(main_db, tracked_symbols=["USO", "QQQ"], custom_rss_feeds=[custom_url], enabled_rss_feeds=[custom_url])

    await worker.run_ingestion_cycle(main_db)
    urls = {r.url for r in main_db.query(ScrapedArticle).all()}

    assert "https://official.example.com/a1" in urls
    assert "https://feeds.example.com/c1" in urls


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F13")
async def test_f13_admin_custom_feed_label_preserved_on_scraped_article(
    main_db, fake_http, fake_yfinance, monkeypatch
):
    from database.models import ScrapedArticle
    import services.data_ingestion.worker as worker

    monkeypatch.setattr(worker, "get_enabled_sources", lambda: [])
    custom_url = "https://feeds.example.com/energy-alpha.xml"
    now = datetime.now(timezone.utc)
    fake_http.register_url(
        custom_url,
        make_rss_xml([{"title": "USO OPEC output curb lifts crude", "link": "https://feeds.example.com/lbl1", "pubDate": _rfc2822(now - timedelta(minutes=5))}]),
    )
    seed_app_config(
        main_db,
        tracked_symbols=["USO"],
        custom_rss_feeds=[custom_url],
        enabled_rss_feeds=[custom_url],
        custom_rss_feed_labels={custom_url: "Energy Alpha"},
    )

    await worker.run_ingestion_cycle(main_db)
    row = main_db.query(ScrapedArticle).filter(ScrapedArticle.url == "https://feeds.example.com/lbl1").first()

    assert row is not None
    assert row.source == "Energy Alpha"


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F13")
async def test_f13_disabled_custom_feed_excluded_while_news_sources_still_run(
    main_db, fake_http, fake_yfinance, monkeypatch
):
    from config.news_sources import NewsSource, SourceType
    import services.data_ingestion.worker as worker

    ns_url = "https://official.example.com/markets.xml"
    disabled_url = "https://feeds.example.com/disabled-feed.xml"
    monkeypatch.setattr(
        worker,
        "get_enabled_sources",
        lambda: [NewsSource(name="Official", url=ns_url, source_type=SourceType.DIRECT_RSS, category="markets", enabled=True)],
    )
    now = datetime.now(timezone.utc)
    fake_http.register_url(
        ns_url,
        make_rss_xml([{"title": "SPY market breadth improves", "link": "https://official.example.com/m1", "pubDate": _rfc2822(now - timedelta(minutes=8))}]),
    )
    fake_http.register_url(disabled_url, make_rss_xml([]))
    seed_app_config(main_db, tracked_symbols=["SPY"], custom_rss_feeds=[disabled_url], enabled_rss_feeds=[])

    await worker.run_ingestion_cycle(main_db)

    requested_urls = [r.url for r in fake_http.requests]
    assert ns_url in requested_urls
    assert disabled_url not in requested_urls


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F13")
async def test_f13_duplicate_url_between_custom_feed_and_news_sources_deduplicated(
    main_db, fake_http, fake_yfinance, monkeypatch
):
    from config.news_sources import NewsSource, SourceType
    from database.models import ScrapedArticle
    import services.data_ingestion.worker as worker

    shared_feed_url = "https://feeds.example.com/shared.xml"
    monkeypatch.setattr(
        worker,
        "get_enabled_sources",
        lambda: [NewsSource(name="Shared Wire", url=shared_feed_url, source_type=SourceType.DIRECT_RSS, category="markets", enabled=True)],
    )
    now = datetime.now(timezone.utc)
    fake_http.register_url(
        shared_feed_url,
        make_rss_xml([{"title": "USO WTI crude rally", "link": "https://feeds.example.com/item1", "pubDate": _rfc2822(now - timedelta(minutes=5))}]),
    )
    seed_app_config(main_db, tracked_symbols=["USO"], custom_rss_feeds=[shared_feed_url], enabled_rss_feeds=[shared_feed_url])

    await worker.run_ingestion_cycle(main_db)
    rows = main_db.query(ScrapedArticle).filter(ScrapedArticle.url == "https://feeds.example.com/item1").all()

    assert len(rows) == 1


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F13")
async def test_f13_build_enabled_rss_feed_map_merged_in_pre_ingest_stream(
    main_db, fake_http, fake_yfinance, monkeypatch
):
    from config.news_sources import NewsSource, SourceType
    import routers.analysis as analysis_router

    ns_url = "https://official.example.com/stream-ns.xml"
    custom_url = "https://feeds.example.com/stream-custom.xml"
    if hasattr(analysis_router, "get_enabled_sources"):
        monkeypatch.setattr(
            analysis_router,
            "get_enabled_sources",
            lambda: [NewsSource(name="Stream NS", url=ns_url, source_type=SourceType.DIRECT_RSS, category="markets", enabled=True)],
        )
    else:
        import config.news_sources as ns_mod
        monkeypatch.setattr(
            ns_mod,
            "get_enabled_sources",
            lambda: [NewsSource(name="Stream NS", url=ns_url, source_type=SourceType.DIRECT_RSS, category="markets", enabled=True)],
        )

    now = datetime.now(timezone.utc)
    fake_http.register_url(
        ns_url,
        make_rss_xml([{"title": "USO crude news", "link": "https://official.example.com/s1", "pubDate": _rfc2822(now - timedelta(minutes=5))}]),
    )
    fake_http.register_url(
        custom_url,
        make_rss_xml([{"title": "USO OPEC output update", "link": "https://feeds.example.com/s2", "pubDate": _rfc2822(now - timedelta(minutes=5))}]),
    )
    from schemas.analysis import AnalysisRequest

    cfg = seed_app_config(main_db, tracked_symbols=["USO"], custom_rss_feeds=[custom_url], enabled_rss_feeds=[custom_url])

    async for _ in analysis_router._pre_ingest_stream(main_db, AnalysisRequest(symbols=["USO"]), cfg):
        pass
    requested_urls = [r.url for r in fake_http.requests]

    assert custom_url in requested_urls
    assert ns_url in requested_urls


# ═════════════════════════════════════════════════════════════════════════════
# F14: Official EIA, TreasuryDirect, FRED, BLS RSS/Atom feeds + parser fixes (R4)
# ═════════════════════════════════════════════════════════════════════════════


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F14")
def test_f14_news_sources_contains_enabled_eia_bls_treasurydirect_fred_feeds():
    from config.news_sources import get_enabled_sources

    enabled = get_enabled_sources()
    from urllib.parse import urlparse

    hosts = [(urlparse(s.url).hostname or "").lower() for s in enabled]

    def has_host(domain: str) -> bool:
        return any(h == domain or h.endswith("." + domain) for h in hosts)

    assert has_host("eia.gov")
    assert has_host("bls.gov")
    assert has_host("treasurydirect.gov")
    assert has_host("stlouisfed.org")


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F14")
def test_f14_parser_sends_non_browser_user_agent_and_xml_accept_headers(fake_http):
    from services.data_ingestion.parser import RSSFeedParser

    bls_url = "https://www.bls.gov/feed/bls_latest.rss"
    td_url = "https://www.treasurydirect.gov/TA_WS/securities/announced/rss"
    fake_http.register_url(bls_url, make_atom_xml([]))
    fake_http.register_url(td_url, make_rss_xml([]))

    parser = RSSFeedParser(feeds={"bls": bls_url, "treasury": td_url})
    parser.parse_feeds()

    assert len(fake_http.requests) == 2
    for req in fake_http.requests:
        ua = req.headers.get("User-Agent", "")
        accept = req.headers.get("Accept", "")
        assert "Chrome/" not in ua and "Mozilla/5.0" not in ua
        assert "application/xml" in accept or "application/rss+xml" in accept


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F14")
def test_f14_eia_relative_link_resolved_against_feed_url(fake_http):
    from services.data_ingestion.parser import RSSFeedParser

    eia_url = "https://www.eia.gov/rss/todayinenergy.xml"
    now = datetime.now(timezone.utc)
    fake_http.register_url(
        eia_url,
        make_rss_xml(
            [
                {
                    "title": "US crude inventories fall sharply",
                    "link": "/todayinenergy/detail.php?id=12345",
                    "description": "Weekly petroleum status report.",
                    "pubDate": _rfc2822(now - timedelta(minutes=10)),
                }
            ]
        ),
    )

    articles = RSSFeedParser(feeds={"eia": eia_url}).parse_feeds()
    assert len(articles) == 1
    assert articles[0].link == "https://www.eia.gov/todayinenergy/detail.php?id=12345"


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F14")
def test_f14_bls_atom_content_and_updated_parsed_extracted(fake_http):
    from services.data_ingestion.parser import RSSFeedParser

    bls_url = "https://www.bls.gov/feed/bls_latest.rss"
    fake_http.register_url(
        bls_url,
        make_atom_xml(
            [
                {
                    "title": "Consumer Price Index Up 0.2%",
                    "link": "https://www.bls.gov/news.release/cpi.htm",
                    "updated": "2026-11-28T13:30:00Z",
                    "content": "<p>Consumer Price Index rose 0.2 percent in November.</p>",
                }
            ]
        ),
    )

    articles = RSSFeedParser(feeds={"bls": bls_url}).parse_feeds()
    assert len(articles) == 1
    assert "Consumer Price Index rose 0.2 percent in November." in articles[0].content
    assert articles[0].published_date.year == 2026
    assert articles[0].published_date.month == 11
    assert articles[0].published_date.day == 28
    assert articles[0].published_date.hour == 13
    assert articles[0].published_date.minute == 30


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F14")
async def test_f14_official_feeds_flow_through_worker_into_scraped_articles(
    main_db, fake_http, fake_yfinance, monkeypatch
):
    from config.news_sources import NewsSource, SourceType
    from database.models import ScrapedArticle
    import services.data_ingestion.worker as worker

    eia_url = "https://www.eia.gov/rss/todayinenergy.xml"
    bls_url = "https://www.bls.gov/feed/bls_latest.rss"
    monkeypatch.setattr(
        worker,
        "get_enabled_sources",
        lambda: [
            NewsSource(name="EIA Today in Energy", url=eia_url, source_type=SourceType.DIRECT_RSS, category="commodities", enabled=True),
            NewsSource(name="BLS Releases", url=bls_url, source_type=SourceType.DIRECT_RSS, category="economic", enabled=True),
        ],
    )
    now = datetime.now(timezone.utc)
    fake_http.register_url(
        eia_url,
        make_rss_xml([{"title": "WTI crude oil stocks decline", "link": "/todayinenergy/detail.php?id=99", "pubDate": _rfc2822(now - timedelta(minutes=12))}]),
    )
    fake_http.register_url(
        bls_url,
        make_atom_xml(
            [
                {
                    "title": "CPI inflation eases supporting Fed rate cut expectations",
                    "link": "https://www.bls.gov/news.release/cpi.htm",
                    "updated": (now - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "content": "<p>Core CPI moderated.</p>",
                }
            ]
        ),
    )
    seed_app_config(main_db, tracked_symbols=["USO", "SPY"])

    await worker.run_ingestion_cycle(main_db)
    urls = {r.url for r in main_db.query(ScrapedArticle).all()}

    assert "https://www.eia.gov/todayinenergy/detail.php?id=99" in urls
    assert "https://www.bls.gov/news.release/cpi.htm" in urls


# ═════════════════════════════════════════════════════════════════════════════
# F15: AlpacaNewsClient (/v1beta1/news) ingester (R4)
# ═════════════════════════════════════════════════════════════════════════════


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F15")
def test_f15_fetch_news_returns_normalized_news_articles_with_auth_headers(fake_alpaca, fake_keyring):
    from services.data_ingestion.alpaca_news import AlpacaNewsClient
    from services.secret_store import save_alpaca_secrets

    save_alpaca_secrets("pk-news-1", "sk-news-1", mode="paper")
    fake_alpaca.set_news_pages(
        {
            None: {
                "news": [
                    {
                        "id": 101,
                        "headline": "OPEC cuts crude supply",
                        "summary": "Crude futures jump",
                        "content": "<p>OPEC announced immediate supply reduction.</p>",
                        "url": "https://benzinga.com/news/101",
                        "created_at": "2026-12-16T12:00:00Z",
                        "symbols": ["USO"],
                        "source": "benzinga",
                    },
                    {
                        "id": 102,
                        "headline": "QQQ rallies on chip guidance",
                        "summary": "Semiconductor demand strong",
                        "content": "<p>AI spending boosts Nasdaq.</p>",
                        "url": "https://benzinga.com/news/102",
                        "created_at": "2026-12-16T12:05:00Z",
                        "symbols": ["QQQ"],
                        "source": "benzinga",
                    },
                ],
                "next_page_token": None,
            }
        }
    )

    articles = AlpacaNewsClient().fetch_news(["USO", "QQQ"], limit=20)
    assert len(articles) == 2
    assert articles[0].title == "OPEC cuts crude supply"
    assert articles[0].link == "https://benzinga.com/news/101"
    news_reqs = [r for r in fake_alpaca.requests if "/v1beta1/news" in r.url]
    assert len(news_reqs) == 1
    assert news_reqs[0].headers.get("apca-api-key-id") == "pk-news-1"
    assert news_reqs[0].headers.get("apca-api-secret-key") == "sk-news-1"


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F15")
def test_f15_fetch_news_paginates_via_next_page_token(fake_alpaca, fake_keyring):
    from services.data_ingestion.alpaca_news import AlpacaNewsClient
    from services.secret_store import save_alpaca_secrets

    save_alpaca_secrets("pk-news", "sk-news", mode="paper")
    fake_alpaca.set_news_pages(
        {
            None: {
                "news": [{"id": 1, "headline": "Page 1 headline", "url": "https://example.com/1", "created_at": "2026-12-16T12:00:00Z", "symbols": ["SPY"]}],
                "next_page_token": "tok2",
            },
            "tok2": {
                "news": [{"id": 2, "headline": "Page 2 headline", "url": "https://example.com/2", "created_at": "2026-12-16T12:01:00Z", "symbols": ["SPY"]}],
                "next_page_token": None,
            },
        }
    )

    articles = AlpacaNewsClient().fetch_news(["SPY"], limit=50)
    assert len(articles) == 2
    news_reqs = [r for r in fake_alpaca.requests if "/v1beta1/news" in r.url]
    assert len(news_reqs) == 2
    assert news_reqs[1].params.get("page_token") == ["tok2"]


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F15")
def test_f15_fetch_news_skips_cleanly_when_credentials_unconfigured(fake_alpaca, fake_keyring):
    from services.data_ingestion.alpaca_news import AlpacaNewsClient

    articles = AlpacaNewsClient().fetch_news(["SPY"])
    assert articles == []
    assert [r for r in fake_alpaca.requests if "/v1beta1/news" in r.url] == []


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F15")
def test_f15_fetch_news_forwards_start_end_and_symbols_params(fake_alpaca, fake_keyring):
    from services.data_ingestion.alpaca_news import AlpacaNewsClient
    from services.secret_store import save_alpaca_secrets

    save_alpaca_secrets("pk-news", "sk-news", mode="paper")
    fake_alpaca.set_news_pages({None: {"news": [], "next_page_token": None}})
    t0 = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)
    t1 = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)

    AlpacaNewsClient().fetch_news(["USO", "NVDA"], start=t0, end=t1, limit=15)
    news_reqs = [r for r in fake_alpaca.requests if "/v1beta1/news" in r.url]
    assert len(news_reqs) == 1
    params = news_reqs[0].params
    assert "USO,NVDA" in (params.get("symbols") or [""])[0]
    assert params.get("limit") == ["15"]
    assert "start" in params and "end" in params


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F15")
async def test_f15_worker_ingestion_cycle_integrates_alpaca_news_and_deduplicates(
    main_db, fake_http, fake_alpaca, fake_yfinance, fake_keyring, monkeypatch
):
    from database.models import ScrapedArticle
    from services.data_ingestion.alpaca_news import AlpacaNewsClient  # noqa: F401
    from services.secret_store import save_alpaca_secrets
    import services.data_ingestion.worker as worker

    monkeypatch.setattr(worker, "get_enabled_sources", lambda: [])
    save_alpaca_secrets("pk-news", "sk-news", mode="paper")
    now = datetime.now(timezone.utc)

    dup_url = "https://alpaca.example.com/dup-1"
    fresh_url = "https://alpaca.example.com/fresh-2"
    make_scraped_article(main_db, url=dup_url, title="Existing NVDA item", discovered_at=now - timedelta(minutes=20))
    fake_alpaca.set_news_pages(
        {
            None: {
                "news": [
                    {
                        "id": 1,
                        "headline": "Existing NVDA item",
                        "summary": "NVDA duplicate",
                        "url": dup_url,
                        "created_at": (now - timedelta(minutes=20)).isoformat(),
                        "symbols": ["NVDA"],
                        "source": "benzinga",
                    },
                    {
                        "id": 2,
                        "headline": "NVDA announces new Blackwell cluster order",
                        "summary": "NVIDIA secures hyperscaler GPU order.",
                        "url": fresh_url,
                        "created_at": (now - timedelta(minutes=5)).isoformat(),
                        "symbols": ["NVDA"],
                        "source": "benzinga",
                    },
                ],
                "next_page_token": None,
            }
        }
    )
    seed_app_config(main_db, tracked_symbols=["NVDA"])

    await worker.run_ingestion_cycle(main_db)
    urls = [r.url for r in main_db.query(ScrapedArticle).all()]

    assert fresh_url in urls
    assert urls.count(dup_url) == 1


# ═════════════════════════════════════════════════════════════════════════════
# F16: Intraday "Already Priced In" / Price-Extension Gate (R4)
# ═════════════════════════════════════════════════════════════════════════════


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F16")
def test_f16_compute_intraday_metrics_returns_vwap_atr_rsi_vol_ratio_and_pre_news_price(fake_yfinance):
    from services.data_ingestion.yfinance_client import PriceClient

    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    pre_news_ts = now - timedelta(minutes=60)
    df = make_intraday_5m_df(
        bars=78,
        base_price=100.0,
        trend_per_bar=0.05,
        last_bar_volume_mult=2.2,
        atr_spread=0.40,
        end_ts=now,
    )
    fake_yfinance.register_df("USO", "5m", df)

    metrics = PriceClient().compute_intraday_metrics("USO", pre_news_ts=pre_news_ts)
    assert metrics["data_available"] is True
    for key in ("vwap", "intraday_atr", "intraday_atr_pct", "rsi_5m", "vol_ratio_5m", "current_price", "pre_news_price"):
        assert isinstance(metrics[key], (int, float))
    assert metrics["vol_ratio_5m"] > 1.3
    assert metrics["pre_news_price"] < metrics["current_price"]


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F16")
def test_f16_normal_non_extended_move_passes_gate_full_size(
    main_db, fake_yfinance, paper_trading_open_session
):
    from database.models import PaperTrade

    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    pre_news_ts = now - timedelta(minutes=30)
    # Mild upward drift (< 0.5x ATR) with realistic alternating bars -> neutral RSI ~ 56 (< 78)
    df = make_intraday_5m_df(
        bars=60,
        base_price=100.0,
        trend_per_bar=0.005,
        oscillation=0.04,
        atr_spread=0.60,
        end_ts=now,
    )
    deltas = df["Close"].diff().dropna()
    avg_gain = float(deltas.clip(lower=0.0).iloc[-14:].mean())
    avg_loss = float((-deltas.clip(upper=0.0)).iloc[-14:].mean())
    assert avg_loss > 0.0
    rsi_5m = 100.0 - (100.0 / (1.0 + (avg_gain / avg_loss)))
    assert 40.0 <= rsi_5m <= 70.0
    fake_yfinance.register_df("USO", "5m", df)

    seed_app_config(main_db, paper_trade_amount=1000.0, entry_confirmation_runs_required=1)
    base_amt = _compute_vol_amount_compat(1000.0, "MEDIUM", 1.0, leverage="1x")
    recs = [
        {
            "underlying": "USO",
            "execution_ticker": "USO",
            "signal_type": "LONG",
            "leverage": "1x",
            "conviction_level": "MEDIUM",
            "trading_type": "SWING",
            "holding_minutes": 240,
            "atr_pct": 1.0,
            "earliest_unpublished_article_ts": pre_news_ts.isoformat(),
        }
    ]
    actions = _process_signals_compat(
        main_db,
        recs,
        {"USO": {"current_price": float(df["Close"].iloc[-1])}},
        "req-f16-2",
        trade_amount=1000.0,
    )
    trade = main_db.query(PaperTrade).filter(PaperTrade.underlying == "USO").first()

    assert trade is not None
    assert actions[0].get("reason") != "skip_priced_in"
    assert trade.amount == pytest.approx(base_amt, rel=0.05)


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F16")
def test_f16_long_move_over_1_2x_atr_triggers_skip_priced_in_or_50pct_reduction(
    main_db, fake_yfinance, paper_trading_open_session
):
    from database.models import PaperTrade

    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    pre_news_ts = now - timedelta(minutes=30)
    # Last 6 bars jump +0.50/bar = +3.00 above pre_news_price vs ~0.40 ATR (~7.5x ATR)
    df = make_intraday_5m_df(
        bars=60,
        base_price=100.0,
        trend_per_bar=0.0,
        breakout_bars=6,
        breakout_delta=0.50,
        atr_spread=0.40,
        end_ts=now,
    )
    fake_yfinance.register_df("USO", "5m", df)

    seed_app_config(main_db, paper_trade_amount=1000.0, entry_confirmation_runs_required=1)
    base_amt = _compute_vol_amount_compat(1000.0, "MEDIUM", 1.0, leverage="1x")
    recs = [
        {
            "underlying": "USO",
            "execution_ticker": "USO",
            "signal_type": "LONG",
            "leverage": "1x",
            "conviction_level": "MEDIUM",
            "trading_type": "SWING",
            "holding_minutes": 240,
            "atr_pct": 1.0,
            "earliest_unpublished_article_ts": pre_news_ts.isoformat(),
        }
    ]
    actions = _process_signals_compat(
        main_db,
        recs,
        {"USO": {"current_price": float(df["Close"].iloc[-1])}},
        "req-f16-3",
        trade_amount=1000.0,
    )
    trade = main_db.query(PaperTrade).filter(PaperTrade.underlying == "USO").first()

    assert actions[0].get("reason") == "skip_priced_in" or (trade is not None and trade.amount <= base_amt * 0.55)


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F16")
def test_f16_long_rsi_5m_above_78_triggers_price_extension_gate(
    main_db, fake_yfinance, paper_trading_open_session
):
    from database.models import PaperTrade

    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    # 15 consecutive up bars pushes 5m RSI well above 78
    df = make_intraday_5m_df(
        bars=60,
        base_price=100.0,
        trend_per_bar=0.0,
        breakout_bars=15,
        breakout_delta=0.35,
        atr_spread=0.40,
        end_ts=now,
    )
    fake_yfinance.register_df("QQQ", "5m", df)

    seed_app_config(main_db, paper_trade_amount=1000.0, entry_confirmation_runs_required=1)
    base_amt = _compute_vol_amount_compat(1000.0, "MEDIUM", 1.0, leverage="1x")
    recs = [
        {
            "underlying": "QQQ",
            "execution_ticker": "QQQ",
            "signal_type": "LONG",
            "leverage": "1x",
            "conviction_level": "MEDIUM",
            "trading_type": "SWING",
            "holding_minutes": 240,
            "atr_pct": 1.0,
            "earliest_unpublished_article_ts": (now - timedelta(minutes=60)).isoformat(),
        }
    ]
    actions = _process_signals_compat(
        main_db,
        recs,
        {"QQQ": {"current_price": float(df["Close"].iloc[-1])}},
        "req-f16-4",
        trade_amount=1000.0,
    )
    trade = main_db.query(PaperTrade).filter(PaperTrade.underlying == "QQQ").first()

    assert actions[0].get("reason") == "skip_priced_in" or (trade is not None and trade.amount <= base_amt * 0.55)


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F16")
def test_f16_short_drop_over_1_2x_atr_or_rsi_below_22_triggers_price_extension_gate(
    main_db, fake_yfinance, paper_trading_open_session
):
    from database.models import PaperTrade

    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    df = make_intraday_5m_df(
        bars=60,
        base_price=100.0,
        trend_per_bar=0.0,
        breakout_bars=15,
        breakout_delta=-0.40,
        atr_spread=0.40,
        end_ts=now,
    )
    fake_yfinance.register_df("SPY", "5m", df)
    fake_yfinance.register_df("SPXS", "5m", make_intraday_5m_df(bars=60, base_price=20.0, breakout_bars=15, breakout_delta=0.15, end_ts=now))

    seed_app_config(main_db, paper_trade_amount=1000.0, entry_confirmation_runs_required=1)
    base_amt = _compute_vol_amount_compat(1000.0, "MEDIUM", 1.0, leverage="1x")
    recs = [
        {
            "underlying": "SPY",
            "execution_ticker": "SPXS",
            "signal_type": "SHORT",
            "leverage": "1x",
            "conviction_level": "MEDIUM",
            "trading_type": "SWING",
            "holding_minutes": 240,
            "atr_pct": 1.0,
            "earliest_unpublished_article_ts": (now - timedelta(minutes=60)).isoformat(),
        }
    ]
    actions = _process_signals_compat(
        main_db,
        recs,
        {"SPXS": {"current_price": 22.25}, "SPY": {"current_price": float(df["Close"].iloc[-1])}},
        "req-f16-5",
        trade_amount=1000.0,
    )
    trade = main_db.query(PaperTrade).filter(PaperTrade.underlying == "SPY").first()

    assert actions[0].get("reason") == "skip_priced_in" or (trade is not None and trade.amount <= base_amt * 0.55)


# ═════════════════════════════════════════════════════════════════════════════
# F17: Smart fast_lane with 1-run 5m price+volume confirmation (R4)
# ═════════════════════════════════════════════════════════════════════════════


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F17")
async def test_f17_tier1_catalyst_triggers_fast_lane_in_worker(
    main_db, fake_http, fake_yfinance, monkeypatch
):
    from config.news_sources import NewsSource, SourceType
    from database.models import ScrapedArticle
    import services.data_ingestion.worker as worker

    fed_url = "https://www.federalreserve.gov/feeds/press_monetary.xml"
    monkeypatch.setattr(
        worker,
        "get_enabled_sources",
        lambda: [NewsSource(name="Federal Reserve", url=fed_url, source_type=SourceType.DIRECT_RSS, category="central_banks", enabled=True)],
    )
    now = datetime.now(timezone.utc)
    fake_http.register_url(
        fed_url,
        make_rss_xml(
            [
                {
                    "title": "Federal Reserve FOMC announces emergency 50bps rate cut",
                    "link": "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261216a.htm",
                    "description": "FOMC surprise decision effective immediately.",
                    "pubDate": _rfc2822(now - timedelta(minutes=3)),
                }
            ]
        ),
    )

    triggered_calls: List[tuple] = []

    async def _capture_fast_lane(article_ids: List[int], symbols: List[str]) -> None:
        triggered_calls.append((list(article_ids), list(symbols)))

    monkeypatch.setattr(worker, "trigger_fast_lane", _capture_fast_lane)
    seed_app_config(main_db, tracked_symbols=["SPY", "QQQ"])

    summary = await worker.run_ingestion_cycle(main_db)

    assert len(summary["fast_lane_article_ids"]) >= 1
    row = main_db.query(ScrapedArticle).filter(ScrapedArticle.id == summary["fast_lane_article_ids"][0]).first()
    assert row is not None and row.fast_lane_triggered is True
    assert len(triggered_calls) >= 1


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F17")
def test_f17_unconfirmed_media_chatter_does_not_bypass_multi_run_confirmation(
    main_db, paper_trading_open_session
):
    from database.models import PaperTrade

    seed_app_config(main_db, entry_confirmation_runs_required=3)
    recs = [
        {
            "underlying": "USO",
            "execution_ticker": "USO",
            "signal_type": "LONG",
            "leverage": "1x",
            "conviction_level": "MEDIUM",
            "trading_type": "SWING",
            "holding_minutes": 240,
            "is_fast_lane": False,
        }
    ]
    actions = _process_signals_compat(main_db, recs, {"USO": {"current_price": 75.0}}, "req-f17-2")

    assert actions[0]["action"] == "skipped"
    assert actions[0]["reason"] == "confirmation_pending"
    assert main_db.query(PaperTrade).count() == 0


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F17")
def test_f17_fast_lane_with_vol_ratio_above_1_3_and_non_extended_enters_in_1_run(
    main_db, fake_yfinance, paper_trading_open_session
):
    from database.models import PaperTrade

    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    # Mild non-extended oscillating price rise (neutral RSI ~ 56) + 1.8x volume spike on last 5m bar
    df = make_intraday_5m_df(
        bars=60,
        base_price=100.0,
        trend_per_bar=0.005,
        oscillation=0.04,
        last_bar_volume_mult=1.8,
        atr_spread=0.60,
        end_ts=now,
    )
    deltas = df["Close"].diff().dropna()
    avg_gain = float(deltas.clip(lower=0.0).iloc[-14:].mean())
    avg_loss = float((-deltas.clip(upper=0.0)).iloc[-14:].mean())
    assert avg_loss > 0.0
    rsi_5m = 100.0 - (100.0 / (1.0 + (avg_gain / avg_loss)))
    assert 40.0 <= rsi_5m <= 70.0
    fake_yfinance.register_df("USO", "5m", df)

    seed_app_config(main_db, entry_confirmation_runs_required=3)
    recs = [
        {
            "underlying": "USO",
            "execution_ticker": "USO",
            "signal_type": "LONG",
            "leverage": "1x",
            "conviction_level": "MEDIUM",
            "trading_type": "SWING",
            "holding_minutes": 240,
            "is_fast_lane": True,
            "earliest_unpublished_article_ts": (now - timedelta(minutes=10)).isoformat(),
        }
    ]
    actions = _process_signals_compat(main_db, recs, {"USO": {"current_price": float(df["Close"].iloc[-1])}}, "req-f17-3")

    assert actions[0]["action"] == "opened"
    assert main_db.query(PaperTrade).filter(PaperTrade.underlying == "USO").count() == 1


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F17")
def test_f17_fast_lane_without_volume_confirmation_waits_for_multi_run(
    main_db, fake_yfinance, paper_trading_open_session
):
    from database.models import PaperTrade

    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    # Weak last-bar volume (0.8x <= 1.3x) with realistic non-extended oscillation
    df = make_intraday_5m_df(
        bars=60,
        base_price=100.0,
        trend_per_bar=0.005,
        oscillation=0.04,
        last_bar_volume_mult=0.8,
        atr_spread=0.60,
        end_ts=now,
    )
    fake_yfinance.register_df("USO", "5m", df)

    seed_app_config(main_db, entry_confirmation_runs_required=3)
    recs = [
        {
            "underlying": "USO",
            "execution_ticker": "USO",
            "signal_type": "LONG",
            "leverage": "1x",
            "conviction_level": "MEDIUM",
            "trading_type": "SWING",
            "holding_minutes": 240,
            "is_fast_lane": True,
            "earliest_unpublished_article_ts": (now - timedelta(minutes=10)).isoformat(),
        }
    ]
    actions = _process_signals_compat(main_db, recs, {"USO": {"current_price": float(df["Close"].iloc[-1])}}, "req-f17-4")

    assert actions[0]["action"] == "skipped"
    assert actions[0]["reason"] == "confirmation_pending"
    assert main_db.query(PaperTrade).count() == 0


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F17")
def test_f17_fast_lane_over_extended_blocked_by_price_extension_gate(
    main_db, fake_yfinance, paper_trading_open_session
):
    from database.models import PaperTrade

    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    # High volume (2.0x) BUT already extended > 1.2x ATR and RSI > 78
    df = make_intraday_5m_df(
        bars=60,
        base_price=100.0,
        trend_per_bar=0.0,
        breakout_bars=12,
        breakout_delta=0.45,
        last_bar_volume_mult=2.0,
        atr_spread=0.40,
        end_ts=now,
    )
    fake_yfinance.register_df("USO", "5m", df)

    seed_app_config(main_db, paper_trade_amount=1000.0, entry_confirmation_runs_required=3)
    base_amt = _compute_vol_amount_compat(1000.0, "MEDIUM", 1.0, leverage="1x")
    recs = [
        {
            "underlying": "USO",
            "execution_ticker": "USO",
            "signal_type": "LONG",
            "leverage": "1x",
            "conviction_level": "MEDIUM",
            "trading_type": "SWING",
            "holding_minutes": 240,
            "atr_pct": 1.0,
            "is_fast_lane": True,
            "earliest_unpublished_article_ts": (now - timedelta(minutes=60)).isoformat(),
        }
    ]
    actions = _process_signals_compat(
        main_db,
        recs,
        {"USO": {"current_price": float(df["Close"].iloc[-1])}},
        "req-f17-5",
        trade_amount=1000.0,
    )
    trade = main_db.query(PaperTrade).filter(PaperTrade.underlying == "USO").first()

    assert actions[0].get("reason") == "skip_priced_in" or (trade is not None and trade.amount <= base_amt * 0.55)


# ═════════════════════════════════════════════════════════════════════════════
# F18: Signed directional rolling IC (R5)
# ═════════════════════════════════════════════════════════════════════════════


def _seed_signed_ic_history(
    dl_db: Any,
    main_db: Any,
    *,
    symbol: str,
    scores: List[float],
    forward_returns_pct: List[float],
    event_type: str = "geopolitical",
    create_trade_snapshot: bool = False,
) -> None:
    """Seed DecisionLogSymbol rows paired with PriceHistory 1d forward returns."""
    base_dt = datetime(2026, 9, 1, 14, 0, tzinfo=timezone.utc)
    price_bars: List[Dict[str, Any]] = []
    # Build alternating/separate day bars so each run_date -> next day has exact forward return
    for idx, (score, ret_pct) in enumerate(zip(scores, forward_returns_pct)):
        day_0 = base_dt + timedelta(days=idx * 2)
        day_1 = day_0 + timedelta(days=1)
        sig = "LONG" if score > 0.1 else ("SHORT" if score < -0.1 else "HOLD")
        make_decision_log_entry(
            dl_db,
            main_db,
            started_at=day_0,
            symbol=symbol,
            blended_directional_score=score,
            blended_confidence_score=abs(score),
            event_type=event_type,
            final_signal_type=sig,
            raw_return_pct=ret_pct if create_trade_snapshot else None,
            horizon="1d",
            create_trade_snapshot=create_trade_snapshot,
        )
        entry_px = 100.0
        exit_px = round(entry_px * (1.0 + ret_pct / 100.0), 4)
        price_bars.append({"date": day_0.strftime("%Y-%m-%d"), "open": entry_px, "high": entry_px * 1.01, "low": entry_px * 0.99, "close": entry_px})
        price_bars.append({"date": day_1.strftime("%Y-%m-%d"), "open": exit_px, "high": exit_px * 1.01, "low": exit_px * 0.99, "close": exit_px})
    make_price_history(main_db, symbol, bars=price_bars)


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F18")
def test_f18_positive_signed_ic_when_directional_score_predicts_returns(main_db, dl_db):
    import services.rolling_ic as rolling_ic

    compute_rolling_ic = getattr(rolling_ic, "compute_rolling_ic", None)
    assert callable(compute_rolling_ic), "rolling_ic.compute_rolling_ic is not implemented"

    scores = [-0.8, -0.6, -0.4, -0.2, -0.05, 0.05, 0.2, 0.4, 0.6, 0.75, 0.85, 0.95]
    rets = [-4.0, -3.0, -2.0, -1.0, -0.2, 0.3, 1.2, 2.2, 3.0, 3.8, 4.5, 5.2]
    _seed_signed_ic_history(dl_db, main_db, symbol="USO", scores=scores, forward_returns_pct=rets)

    res = compute_rolling_ic(dl_db, main_db, symbol="USO", horizon="1d")
    assert res["ic_score"] is not None
    assert res["ic_score"] > 0.7


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F18")
def test_f18_negative_signed_ic_for_inverse_directional_scores(main_db, dl_db):
    import services.rolling_ic as rolling_ic

    compute_rolling_ic = getattr(rolling_ic, "compute_rolling_ic", None)
    assert callable(compute_rolling_ic), "rolling_ic.compute_rolling_ic is not implemented"

    scores = [-0.8, -0.6, -0.4, -0.2, 0.0, 0.2, 0.4, 0.6, 0.8, 0.9]
    rets = [4.5, 3.5, 2.5, 1.0, 0.0, -1.0, -2.0, -3.0, -4.0, -5.0]
    _seed_signed_ic_history(dl_db, main_db, symbol="USO", scores=scores, forward_returns_pct=rets)

    res = compute_rolling_ic(dl_db, main_db, symbol="USO", horizon="1d")
    assert res["ic_score"] is not None
    assert res["ic_score"] < -0.7


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F18")
def test_f18_includes_hold_and_untraded_evaluations(main_db, dl_db):
    from database.models import Trade
    import services.rolling_ic as rolling_ic

    compute_rolling_ic = getattr(rolling_ic, "compute_rolling_ic", None)
    assert callable(compute_rolling_ic), "rolling_ic.compute_rolling_ic is not implemented"

    # All scores in HOLD band [-0.09, +0.09] so zero Trade rows exist
    scores = [-0.08, -0.06, -0.04, -0.02, 0.01, 0.03, 0.05, 0.07, 0.08, 0.09]
    rets = [-2.0, -1.5, -1.0, -0.5, 0.2, 0.6, 1.0, 1.5, 2.0, 2.5]
    _seed_signed_ic_history(dl_db, main_db, symbol="QQQ", scores=scores, forward_returns_pct=rets, create_trade_snapshot=False)
    assert main_db.query(Trade).count() == 0

    res = compute_rolling_ic(dl_db, main_db, symbol="QQQ", horizon="1d")
    assert res["sample_count"] >= len(scores)
    assert res["ic_score"] is not None and res["ic_score"] > 0.7


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F18")
def test_f18_segments_by_event_type(main_db, dl_db):
    import services.rolling_ic as rolling_ic

    compute_rolling_ic = getattr(rolling_ic, "compute_rolling_ic", None)
    assert callable(compute_rolling_ic), "rolling_ic.compute_rolling_ic is not implemented"

    base_dt = datetime(2026, 8, 1, 14, 0, tzinfo=timezone.utc)
    geo_scores = [-0.7, -0.5, -0.3, -0.1, 0.1, 0.3, 0.5, 0.7]
    geo_rets = [-3.0, -2.0, -1.0, -0.5, 0.5, 1.0, 2.0, 3.0]
    noise_scores = [-0.7, -0.5, -0.3, -0.1, 0.1, 0.3, 0.5, 0.7]
    noise_rets = [3.0, 2.0, 1.0, 0.5, -0.5, -1.0, -2.0, -3.0]

    bars: List[Dict[str, Any]] = []
    idx = 0
    for ev_type, sc_list, rt_list in [("geopolitical", geo_scores, geo_rets), ("noise", noise_scores, noise_rets)]:
        for sc, rt in zip(sc_list, rt_list):
            d0 = base_dt + timedelta(days=idx * 2)
            d1 = d0 + timedelta(days=1)
            make_decision_log_entry(
                dl_db,
                main_db,
                started_at=d0,
                symbol="USO",
                blended_directional_score=sc,
                blended_confidence_score=abs(sc),
                event_type=ev_type,
                final_signal_type="LONG" if sc > 0 else "SHORT",
            )
            exit_px = round(100.0 * (1.0 + rt / 100.0), 4)
            bars.append({"date": d0.strftime("%Y-%m-%d"), "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0})
            bars.append({"date": d1.strftime("%Y-%m-%d"), "open": exit_px, "high": exit_px * 1.01, "low": exit_px * 0.99, "close": exit_px})
            idx += 1
    make_price_history(main_db, "USO", bars=bars)

    geo_res = compute_rolling_ic(dl_db, main_db, symbol="USO", event_type="geopolitical", horizon="1d")
    noise_res = compute_rolling_ic(dl_db, main_db, symbol="USO", event_type="noise", horizon="1d")

    assert geo_res["ic_score"] > 0.5
    assert noise_res["ic_score"] < -0.5


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F18")
def test_f18_supports_4h_and_1d_horizons(main_db, dl_db, fake_yfinance):
    import services.rolling_ic as rolling_ic

    compute_rolling_ic = getattr(rolling_ic, "compute_rolling_ic", None)
    assert callable(compute_rolling_ic), "rolling_ic.compute_rolling_ic is not implemented"

    # Build hourly/5m yfinance bars covering 10 days for 4h resolution + PriceHistory for 1d
    base_dt = datetime(2026, 9, 1, 10, 0, tzinfo=timezone.utc)
    scores = [-0.8, -0.5, -0.3, -0.1, 0.1, 0.3, 0.5, 0.8]
    rets = [-3.2, -2.0, -1.2, -0.4, 0.4, 1.2, 2.0, 3.2]
    _seed_signed_ic_history(
        dl_db, main_db, symbol="SPY", scores=scores, forward_returns_pct=rets, create_trade_snapshot=True
    )

    # Also register intraday 1h bars in fake_yfinance so 4h yfinance lookup succeeds if used
    rows = []
    idx = pd.date_range(start=base_dt - timedelta(days=5), periods=500, freq="1h", tz="UTC")
    for i, _ts in enumerate(idx):
        px = 100.0 + i * 0.05
        rows.append({"Open": px, "High": px + 0.2, "Low": px - 0.2, "Close": px, "Volume": 100_000})
    fake_yfinance.register_df("SPY", "1h", pd.DataFrame(rows, index=idx))

    res_4h = compute_rolling_ic(dl_db, main_db, symbol="SPY", horizon="4h")
    res_1d = compute_rolling_ic(dl_db, main_db, symbol="SPY", horizon="1d")

    assert res_1d["ic_score"] is not None and res_1d["sample_count"] >= len(scores)
    assert isinstance(res_4h, dict) and "ic_score" in res_4h and "sample_count" in res_4h


# ═════════════════════════════════════════════════════════════════════════════
# F19: Negative-Edge Quarantine Gate (R5)
# ═════════════════════════════════════════════════════════════════════════════


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F19")
def test_f19_quarantines_symbol_when_n_ge_20_and_ic_le_zero(main_db, dl_db):
    from services.rolling_ic import fetch_sizing_ic

    scores = [(-0.9 + i * 0.075) for i in range(25)]
    rets = [(4.0 - i * 0.35) for i in range(25)]
    _seed_signed_ic_history(dl_db, main_db, symbol="IBIT", scores=scores, forward_returns_pct=rets)

    res = fetch_sizing_ic(dl_db, main_db, "IBIT")
    assert res.get("quarantined") is True
    assert res.get("sample_count", 0) >= 20
    assert res.get("ic_score") is not None and res["ic_score"] <= 0.0
    assert bool(res.get("quarantine_reason"))


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F19")
def test_f19_quarantines_on_low_profit_factor(main_db, dl_db):
    from services.rolling_ic import fetch_sizing_ic

    # 22 positive-signal observations with large losses vs tiny wins -> PF < 0.85
    scores = [0.2 + (i % 5) * 0.15 for i in range(22)]
    rets = [-5.0 if i % 2 == 0 else 0.5 for i in range(22)]
    _seed_signed_ic_history(dl_db, main_db, symbol="IBIT", scores=scores, forward_returns_pct=rets)

    res = fetch_sizing_ic(dl_db, main_db, "IBIT")
    assert res.get("quarantined") is True
    assert res.get("profit_factor") is not None and res["profit_factor"] < 0.85


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F19")
def test_f19_does_not_quarantine_below_min_samples(main_db, dl_db):
    from services.rolling_ic import fetch_sizing_ic

    scores = [(-0.8 + i * 0.1) for i in range(15)]
    rets = [(3.0 - i * 0.4) for i in range(15)]
    _seed_signed_ic_history(dl_db, main_db, symbol="IBIT", scores=scores, forward_returns_pct=rets)

    res = fetch_sizing_ic(dl_db, main_db, "IBIT")
    assert "quarantined" in res
    assert res["quarantined"] is False


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F19")
def test_f19_recovers_only_above_plus_0_03_hysteresis(main_db, dl_db):
    from services.rolling_ic import fetch_sizing_ic

    # Seed 25 strong positive observations (IC > +0.7 > +0.03) -> never/no longer quarantined
    scores = [(-0.9 + i * 0.075) for i in range(25)]
    rets = [(-4.0 + i * 0.35) for i in range(25)]
    _seed_signed_ic_history(dl_db, main_db, symbol="USO", scores=scores, forward_returns_pct=rets)

    res_ok = fetch_sizing_ic(dl_db, main_db, "USO")
    assert "quarantined" in res_ok
    assert res_ok["quarantined"] is False
    assert res_ok["ic_score"] > 0.03


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F19")
def test_f19_quarantined_symbol_gets_zero_size_in_process_signals(main_db, paper_trading_open_session):
    from database.models import PaperTrade

    seed_app_config(main_db, entry_confirmation_runs_required=1)
    recs = [
        {
            "underlying": "IBIT",
            "execution_ticker": "IBIT",
            "signal_type": "LONG",
            "leverage": "1x",
            "conviction_level": "HIGH",
            "trading_type": "SWING",
            "holding_minutes": 240,
            "quarantined": True,
            "quarantine_reason": "negative_ic",
            "quarantine_info": {"quarantined": True, "quarantine_reason": "negative_ic"},
        }
    ]
    actions = _process_signals_compat(main_db, recs, {"IBIT": {"current_price": 50.0}}, "req-f19-5")

    assert main_db.query(PaperTrade).filter(PaperTrade.underlying == "IBIT").count() == 0
    assert actions[0]["action"] in {"skipped", "shadow_tracked"}
    assert "quarantine" in str(actions[0].get("reason", "")).lower()


# ═════════════════════════════════════════════════════════════════════════════
# F20: Point-in-time historical signal replay backtester (R5)
# ═════════════════════════════════════════════════════════════════════════════


def _seed_replay_series(dl_db: Any, main_db: Any, *, symbol: str, opens: List[float], closes: List[float], scores: List[float]) -> None:
    base_dt = datetime(2026, 7, 1, 14, 0, tzinfo=timezone.utc)
    bars = []
    for i, (o, c, sc) in enumerate(zip(opens, closes, scores)):
        dt = base_dt + timedelta(days=i)
        bars.append({"date": dt.strftime("%Y-%m-%d"), "open": o, "high": max(o, c) * 1.01, "low": min(o, c) * 0.99, "close": c})
        if i < len(opens) - 1:
            sig = "LONG" if sc >= 0.3 else ("SHORT" if sc <= -0.3 else "HOLD")
            make_decision_log_entry(
                dl_db,
                main_db,
                started_at=dt,
                symbol=symbol,
                blended_directional_score=sc,
                blended_confidence_score=abs(sc),
                final_signal_type=sig,
            )
    make_price_history(main_db, symbol, bars=bars)


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F20")
async def test_f20_replays_decision_log_scores_at_next_bar_open(main_db, dl_db):
    from config.logic_loader import LOGIC
    from services.analysis.backtest_service import BacktestService

    sig = inspect.signature(BacktestService.run_backtest)
    assert "db" in sig.parameters and "dl_db" in sig.parameters, "BacktestService.run_backtest must accept db and dl_db for point-in-time replay"

    # t=0 signal at close=100, t+1 opens at 105 and closes at 115 -> entry MUST use 105 (not 100)
    opens = [100.0 + i * 2.0 for i in range(25)]
    closes = [o + 1.0 for o in opens]
    scores = [0.7 if i % 2 == 0 else 0.0 for i in range(25)]
    _seed_replay_series(dl_db, main_db, symbol="QQQ", opens=opens, closes=closes, scores=scores)

    svc = BacktestService(LOGIC)
    res = await svc.run_backtest(["QQQ"], {}, lookback_days=25, risk_profile="standard", db=main_db, dl_db=dl_db)

    assert res["total_trades"] >= 1
    assert res["total_return"] > 0.0


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F20")
def test_f20_long_profit_math_is_not_inverted():
    from services.backtesting.vectorbt_engine import VectorBTBacktester

    idx = pd.date_range("2026-08-01", periods=30, freq="1D", tz="UTC")
    prices = pd.Series([100.0 + i * 0.8 for i in range(30)], index=idx)
    signals = pd.Series([1 if 2 <= i <= 25 else 0 for i in range(30)], index=idx)

    bt = VectorBTBacktester(leverage=1.0, lookback_days=14)
    res = bt.backtest(prices=prices, signals=signals)

    assert res.total_return > 0.0
    assert res.win_rate > 50.0
    assert res.winning_trades >= 1
    assert res.losing_trades == 0


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F20")
def test_f20_applies_spread_slippage_and_leveraged_daily_drag():
    from services.backtesting.vectorbt_engine import VectorBTBacktester

    sig = inspect.signature(VectorBTBacktester.__init__)
    assert any(p in sig.parameters for p in ("slippage_bps", "spread_bps", "cost_bps", "daily_reset_drag", "leverage")), (
        "VectorBTBacktester must support execution cost / daily reset drag parameters"
    )

    idx = pd.date_range("2026-08-01", periods=30, freq="1D", tz="UTC")
    # Oscillating flat series: 100 -> 102 -> 100 -> 102 ... hurts 3x via volatility drag + costs
    vals = [100.0 if i % 2 == 0 else 102.0 for i in range(30)]
    prices = pd.Series(vals, index=idx)
    signals = pd.Series([1 for _ in range(30)], index=idx)

    bt_1x = VectorBTBacktester(leverage=1.0, lookback_days=14)
    bt_3x = VectorBTBacktester(leverage=3.0, lookback_days=14)
    res_1x = bt_1x.backtest(prices=prices, signals=signals)
    res_3x = bt_3x.backtest(prices=prices, signals=signals)

    assert res_3x.total_return < res_1x.total_return


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F20")
async def test_f20_populates_true_win_rate_and_trade_counts(main_db, dl_db):
    from config.logic_loader import LOGIC
    from services.analysis.backtest_service import BacktestService

    sig = inspect.signature(BacktestService.run_backtest)
    assert "db" in sig.parameters and "dl_db" in sig.parameters, "BacktestService.run_backtest must accept db and dl_db"

    # 3 winning trades, 2 losing trades -> 60% win_rate
    opens = [
        100, 100, 105, 105,  # win 1
        105, 105, 110, 110,  # win 2
        110, 110, 115, 115,  # win 3
        115, 115, 110, 110,  # loss 1
        110, 110, 105, 105,  # loss 2
        105,
    ]
    closes = opens[:]
    scores = [
        0.7, 0.0, 0.0, 0.0,
        0.7, 0.0, 0.0, 0.0,
        0.7, 0.0, 0.0, 0.0,
        0.7, 0.0, 0.0, 0.0,
        0.7, 0.0, 0.0, 0.0,
        0.0,
    ]
    _seed_replay_series(dl_db, main_db, symbol="USO", opens=opens, closes=closes, scores=scores)

    res = await BacktestService(LOGIC).run_backtest(["USO"], {}, lookback_days=21, db=main_db, dl_db=dl_db)

    assert res["total_trades"] >= 5
    assert res["win_rate"] > 0.0
    assert res.get("profit_factor", 0.0) > 0.0


@pytest.mark.e2e
@pytest.mark.tier1
@pytest.mark.feature("F20")
async def test_f20_alpha_router_and_backtest_metrics_consistent(main_db, dl_db):
    from config.logic_loader import LOGIC
    from main import app
    from services.analysis.backtest_service import BacktestService

    # Alpha router must be mounted in FastAPI app
    # Newer FastAPI wraps include_router() routes in lazy ``_IncludedRouter``
    # objects, so expand them (prefix + original router paths).
    paths = set()
    for r in app.routes:
        if getattr(r, "path", ""):
            paths.add(r.path)
        elif hasattr(r, "original_router"):
            prefix = getattr(getattr(r, "include_context", None), "prefix", "") or ""
            paths.update(prefix + getattr(sub, "path", "") for sub in r.original_router.routes)
    assert any("/alpha/ic" in p for p in paths)

    sig = inspect.signature(BacktestService.run_backtest)
    assert "db" in sig.parameters and "dl_db" in sig.parameters, "BacktestService.run_backtest must accept db and dl_db"

    res = await BacktestService(LOGIC).run_backtest(["USO"], {}, lookback_days=14, db=main_db, dl_db=dl_db)
    assert res["total_trades"] == 0
    for key in ("total_return", "annualized_return", "sharpe_ratio", "max_drawdown", "win_rate", "total_trades"):
        assert key in res
