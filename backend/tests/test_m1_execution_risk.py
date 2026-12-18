from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.append(str(Path(__file__).resolve().parents[1]))

from config.logic_loader import LOGIC as _L
from database.models import AlpacaOrder, AppConfig, Base, PaperTrade
from schemas.analysis import AnalysisResponse, TradingSignal
from services import paper_trading as pt
from services.alpaca_broker import (
    INVERSE_ETF_MAP,
    AlpacaBroker,
    _has_conflicting_live_position,
    maybe_execute_alpaca_order,
    poll_unfilled_orders,
    reconcile_on_startup,
)
from services.analysis.persistence_service import PersistenceService
from services.paper_trading import (
    _calculate_adaptive_stop_loss,
    _compute_vol_normalized_amount,
    check_open_positions_stops,
    process_signals,
)


@pytest.fixture()
def db_session():
    pt._cron_overlap_keys.clear()
    pt._cron_overlap_underlying_keys.clear()
    pt._last_order_times.clear()
    pt._confirmation_streaks.clear()
    pt._churn_blocked.clear()

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine)
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


def _seed_config(db_session, **overrides):
    defaults = dict(
        id=1,
        auto_run_enabled=True,
        auto_run_interval_minutes=30,
        tracked_symbols=["USO", "BITO", "QQQ", "SPY", "NVDA", "TSLA"],
        custom_symbols=[],
        max_posts=50,
        include_backtest=False,
        lookback_days=14,
        symbol_prompt_overrides={},
        symbol_company_aliases={},
        display_timezone="America/Chicago",
        enabled_rss_feeds=[],
        custom_rss_feeds=[],
        custom_rss_feed_labels={},
        rss_article_detail_mode="normal",
        rss_article_limits={"light": 5, "normal": 15, "detailed": 25},
        data_ingestion_interval_seconds=900,
        snapshot_retention_limit=12,
        extraction_model="",
        reasoning_model="",
        risk_profile="moderate",
        web_research_enabled=False,
        allow_extended_hours_trading=True,
        remote_snapshot_enabled=False,
        remote_snapshot_mode="telegram",
        remote_snapshot_min_pnl_change_usd=5.0,
        remote_snapshot_heartbeat_minutes=360,
        remote_snapshot_interval_minutes=360,
        remote_snapshot_send_on_position_change=True,
        remote_snapshot_include_closed_trades=False,
        remote_snapshot_max_recommendations=4,
        paper_trade_amount=1000.0,
        stop_loss_pct=2.0,
        take_profit_pct=3.0,
        reentry_cooldown_minutes=0,
        entry_confirmation_runs_required=1,
        reentry_no_flip_minutes=0,
        same_day_no_rebuy_minutes=0,
        trailing_warmup_minutes=30,
        trailing_min_favorable_move_pct=1.0,
        accumulate_on_confirmation_enabled=True,
        accumulate_max_multiplier=5.0,
        alpaca_execution_mode="off",
        alpaca_live_trading_enabled=False,
        alpaca_allow_short_selling=False,
        alpaca_fixed_order_size=False,
        alpaca_order_type="market",
        alpaca_limit_slippage_pct=0.002,
        alpaca_max_position_usd=50000.0,
        alpaca_max_total_exposure_usd=100000.0,
        alpaca_daily_loss_limit_usd=5000.0,
        alpaca_max_consecutive_losses=5,
    )
    defaults.update(overrides)
    cfg = AppConfig(**defaults)
    db_session.add(cfg)
    db_session.commit()
    return cfg


def _patch_market_open(monkeypatch):
    monkeypatch.setattr(
        pt,
        "market_status",
        lambda allow_extended_hours=True: {
            "status": "open",
            "label": "Market Open",
            "tradeable": True,
        },
    )
    monkeypatch.setattr(pt, "close_expired_positions", lambda db, alpaca_pending=None: [])
    monkeypatch.setattr(pt, "_opening_range_block", lambda *args, **kwargs: None)


def _open_pos(
    db_session,
    *,
    underlying="QQQ",
    execution_ticker="QQQ",
    signal_type="LONG",
    leverage="1x",
    amount=500.0,
    entry_price=100.0,
    conviction_level="MEDIUM",
    trading_type="SWING",
    entered_min_ago=60,
    trailing_stop_price=None,
    best_price_seen=None,
    window_minutes=720,
):
    now = datetime.now(timezone.utc)
    pos = PaperTrade(
        underlying=underlying,
        execution_ticker=execution_ticker,
        signal_type=signal_type,
        leverage=leverage,
        market_session="open",
        amount=amount,
        original_amount=amount,
        shares=amount / entry_price,
        entry_price=entry_price,
        entered_at=now - timedelta(minutes=entered_min_ago),
        analysis_request_id="prev-req",
        conviction_level=conviction_level,
        trading_type=trading_type,
        holding_period_hours=12,
        holding_window_until=now + timedelta(minutes=window_minutes),
        trailing_stop_price=trailing_stop_price,
        best_price_seen=best_price_seen,
        ramp_stage="probe",
    )
    db_session.add(pos)
    db_session.commit()
    return pos


# ── F1: SL/TP/Trailing-stop ordering ───────────────────────────────────────────


def test_f1_same_direction_signal_closes_immediately_on_stop_loss_no_accumulation(
    db_session, monkeypatch
):
    _seed_config(db_session, stop_loss_pct=2.0, take_profit_pct=3.0)
    _patch_market_open(monkeypatch)
    pos = _open_pos(db_session, underlying="QQQ", execution_ticker="QQQ", entry_price=100.0)

    actions = process_signals(
        db=db_session,
        recommendations=[
            {
                "underlying": "QQQ",
                "execution_ticker": "QQQ",
                "signal_type": "LONG",
                "leverage": "1x",
                "conviction_level": "HIGH",
                "trading_type": "POSITION",
                "holding_minutes": 720,
                "atr_pct": 0.5,
                "has_fresh_news": True,
            }
        ],
        quotes_by_symbol={"QQQ": {"current_price": 97.0}},  # -3.0% <= -2.0% SL
        request_id="req-f1-sl",
        trade_amount=1000.0,
    )

    db_session.refresh(pos)
    assert pos.exited_at is not None
    assert pos.close_reason == "stop_loss_hit"
    assert pos.amount == 500.0  # never accumulated while breaching stop
    assert actions[0]["action"] == "closed"
    assert actions[0]["reason"] == "stop_loss_hit"
    assert "accumulated_amount" not in actions[0]


def test_f1_same_direction_signal_closes_on_take_profit_etf(db_session, monkeypatch):
    _seed_config(db_session, stop_loss_pct=2.0, take_profit_pct=3.0)
    _patch_market_open(monkeypatch)
    pos = _open_pos(db_session, underlying="USO", execution_ticker="USO", entry_price=100.0)

    actions = process_signals(
        db=db_session,
        recommendations=[
            {
                "underlying": "USO",
                "execution_ticker": "USO",
                "signal_type": "LONG",
                "leverage": "1x",
                "conviction_level": "HIGH",
                "trading_type": "POSITION",
                "holding_minutes": 720,
            }
        ],
        quotes_by_symbol={"USO": {"current_price": 104.0}},  # +4.0% >= +3.0% TP
        request_id="req-f1-tp",
        trade_amount=1000.0,
    )

    db_session.refresh(pos)
    assert pos.exited_at is not None
    assert pos.close_reason == "take_profit_hit"
    assert actions[-1]["action"] == "closed"
    assert actions[-1]["reason"] == "take_profit_hit"


def test_f1_trailing_warmup_does_not_skip_stop_loss(db_session, monkeypatch):
    _seed_config(db_session, stop_loss_pct=2.0, trailing_warmup_minutes=30)
    _patch_market_open(monkeypatch)
    pos = _open_pos(
        db_session,
        underlying="QQQ",
        execution_ticker="QQQ",
        entry_price=100.0,
        entered_min_ago=5,  # within 30m trailing warmup
        trailing_stop_price=99.0,
        best_price_seen=100.5,
    )

    actions = process_signals(
        db=db_session,
        recommendations=[
            {
                "underlying": "QQQ",
                "execution_ticker": "QQQ",
                "signal_type": "LONG",
                "leverage": "1x",
                "conviction_level": "MEDIUM",
                "trading_type": "SWING",
                "holding_minutes": 720,
            }
        ],
        quotes_by_symbol={"QQQ": {"current_price": 97.5}},  # -2.5% <= -2.0% SL
        request_id="req-f1-warmup-sl",
        trade_amount=1000.0,
    )

    db_session.refresh(pos)
    assert pos.exited_at is not None
    assert pos.close_reason == "stop_loss_hit"
    assert actions[0]["reason"] == "stop_loss_hit"


def test_f1_adaptive_stop_loss_respects_app_config_override(db_session):
    cfg = _seed_config(db_session, stop_loss_pct=4.5)
    pos = _open_pos(db_session, underlying="QQQ", execution_ticker="QQQ")
    sl = _calculate_adaptive_stop_loss(pos, {}, _L, app_config=cfg)
    assert sl == pytest.approx(4.5)


# ── F2: Preserve trailing_stop_price unless thesis upgrades ─────────────────────


def test_f2_preserves_trailing_stop_unless_thesis_upgrades(db_session, monkeypatch):
    _seed_config(db_session, stop_loss_pct=2.0, take_profit_pct=5.0)
    _patch_market_open(monkeypatch)
    pos = _open_pos(
        db_session,
        underlying="NVDA",
        execution_ticker="NVDA",
        entry_price=100.0,
        conviction_level="MEDIUM",
        trading_type="SWING",
        trailing_stop_price=101.0,
        best_price_seen=104.0,
        window_minutes=999 * 24 * 60,
    )
    orig_window = pos.holding_window_until

    # Same/lower thesis (LOW / VOLATILE_EVENT) must preserve trailing stop, window, and conviction
    actions_same = process_signals(
        db=db_session,
        recommendations=[
            {
                "underlying": "NVDA",
                "execution_ticker": "NVDA",
                "signal_type": "LONG",
                "leverage": "1x",
                "conviction_level": "LOW",
                "trading_type": "VOLATILE_EVENT",
                "holding_minutes": 60,
                "has_fresh_news": False,
            }
        ],
        quotes_by_symbol={"NVDA": {"current_price": 101.5}},  # above 101.0 trail, below 2% tier & 5% TP
        request_id="req-f2-keep",
        trade_amount=1000.0,
    )

    db_session.refresh(pos)
    assert pos.trailing_stop_price == pytest.approx(101.0)
    assert pos.best_price_seen == pytest.approx(104.0)
    assert pos.conviction_level == "MEDIUM"
    assert pos.holding_window_until == orig_window
    assert actions_same[0]["reason"] == "trailing_stop_preserved"

    # Upgraded thesis (HIGH / POSITION) clears trailing stop so upgraded thesis runs fresh
    pt._cron_overlap_keys.clear()
    pt._cron_overlap_underlying_keys.clear()
    actions_up = process_signals(
        db=db_session,
        recommendations=[
            {
                "underlying": "NVDA",
                "execution_ticker": "NVDA",
                "signal_type": "LONG",
                "leverage": "1x",
                "conviction_level": "HIGH",
                "trading_type": "POSITION",
                "holding_minutes": 720,
                "has_fresh_news": False,
            }
        ],
        quotes_by_symbol={"NVDA": {"current_price": 101.5}},
        request_id="req-f2-upgrade",
        trade_amount=1000.0,
    )

    db_session.refresh(pos)
    assert pos.trailing_stop_price is None
    assert pos.best_price_seen is None
    assert pos.conviction_level == "HIGH"
    assert actions_up[0]["reason"] == "window_reset"


# ── F3: Profitable + fresh-news gate on accumulate_on_confirmation ────────────


@pytest.mark.parametrize(
    "px,fresh,expected_reason",
    [
        (99.5, True, "unprofitable_position"),    # -0.5% underwater
        (100.20, True, "unprofitable_position"),  # +0.20% <= 0.25%
        (101.0, False, "no_fresh_news"),          # profitable but no fresh news
        (101.0, None, "no_fresh_news"),           # fail-closed when omitted
    ],
)
def test_f3_accumulation_blocked_by_pnl_or_fresh_news(
    db_session, monkeypatch, px, fresh, expected_reason
):
    _seed_config(db_session, stop_loss_pct=2.0, take_profit_pct=3.0)
    _patch_market_open(monkeypatch)
    pos = _open_pos(db_session, underlying="QQQ", execution_ticker="QQQ", amount=200.0, entry_price=100.0)

    rec = {
        "underlying": "QQQ",
        "execution_ticker": "QQQ",
        "signal_type": "LONG",
        "leverage": "1x",
        "conviction_level": "HIGH",
        "trading_type": "POSITION",
        "holding_minutes": 720,
        "atr_pct": 1.0,
    }
    if fresh is not None:
        rec["has_fresh_news"] = fresh

    actions = process_signals(
        db=db_session,
        recommendations=[rec],
        quotes_by_symbol={"QQQ": {"current_price": px}},
        request_id="req-f3-block",
        trade_amount=1000.0,
    )

    db_session.refresh(pos)
    assert pos.amount == pytest.approx(200.0)
    assert actions[0].get("accumulation_blocked_reason") == expected_reason
    assert "accumulated_amount" not in actions[0]


def test_f3_accumulation_succeeds_when_profitable_and_fresh_news(db_session, monkeypatch):
    _seed_config(db_session, stop_loss_pct=2.0, take_profit_pct=3.0)
    _patch_market_open(monkeypatch)
    pos = _open_pos(db_session, underlying="QQQ", execution_ticker="QQQ", amount=200.0, entry_price=100.0)

    actions = process_signals(
        db=db_session,
        recommendations=[
            {
                "underlying": "QQQ",
                "execution_ticker": "QQQ",
                "signal_type": "LONG",
                "leverage": "1x",
                "conviction_level": "HIGH",
                "trading_type": "POSITION",
                "holding_minutes": 720,
                "atr_pct": 1.0,
                "newest_article_ts": (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(),
            }
        ],
        quotes_by_symbol={"QQQ": {"current_price": 101.0}},  # +1.0% > 0.25%
        request_id="req-f3-allow",
        trade_amount=1000.0,
        has_fresh_news_by_symbol={"QQQ": True},
    )

    db_session.refresh(pos)
    assert pos.amount > 200.0
    assert pos.entry_price > 100.0  # blended entry
    assert actions[0]["action"] == "accumulated"
    assert actions[0]["accumulated_amount"] > 0


def test_f3_persistence_symbol_has_fresh_news_respects_entry_time_and_2h_cutoff(db_session):
    cfg = _seed_config(db_session, symbol_company_aliases={"NVDA": ["nvidia"]})
    now = datetime.now(timezone.utc)
    _open_pos(db_session, underlying="NVDA", execution_ticker="NVDA", entered_min_ago=30)

    svc = PersistenceService(_L)
    stale_post = SimpleNamespace(
        title="Nvidia (NVDA) earnings beat",
        summary="",
        content="Nvidia chip demand rises.",
        published_date=now - timedelta(minutes=45),  # older than position entered_at (30m ago)
    )
    assert svc._symbol_has_fresh_news(db_session, "NVDA", [stale_post], {}, cfg, now) is False

    fresh_post = SimpleNamespace(
        title="Nvidia (NVDA) new AI GPU launch",
        summary="",
        content="Nvidia unveils next-gen datacenter GPU.",
        published_date=now - timedelta(minutes=10),  # newer than 30m-old entry and <2h
    )
    assert svc._symbol_has_fresh_news(db_session, "NVDA", [fresh_post], {}, cfg, now) is True


def test_f3_f4_persistence_passes_fresh_news_and_execution_atr(db_session, monkeypatch):
    _seed_config(db_session)
    now = datetime.now(timezone.utc)
    captured = {}

    def _fake_process_signals(**kwargs):
        captured.update(kwargs)
        return []

    monkeypatch.setattr("services.analysis.persistence_service.paper_process_signals", _fake_process_signals)
    monkeypatch.setattr("services.analysis.persistence_service.trigger_remote_snapshot_delivery", lambda *a, **k: None)

    svc = PersistenceService(_L)
    response = AnalysisResponse(
        request_id="req-persist-f3f4",
        symbols_analyzed=["QQQ"],
        posts_scraped=1,
        processing_time_ms=10.0,
        sentiment_scores={},
        aggregated_sentiment=None,
        trading_signal=TradingSignal(
            signal_type="LONG",
            confidence_score=0.85,
            urgency="HIGH",
            entry_symbol="TQQQ",
            recommendations=[
                {
                    "underlying_symbol": "QQQ",
                    "symbol": "TQQQ",
                    "action": "BUY",
                    "thesis": "LONG",
                    "leverage": "3x",
                    "size_pct": "100.0",
                }
            ],
        ),
        backtest_results=None,
    )
    fresh_post = SimpleNamespace(
        title="Nasdaq QQQ rallies on tech earnings",
        summary="",
        content="QQQ tech stocks surge.",
        published_date=now - timedelta(minutes=15),
    )

    svc._save_analysis_result(
        db=db_session,
        request_id="req-persist-f3f4",
        response=response,
        quotes_by_symbol={"QQQ": {"current_price": 500.0}, "TQQQ": {"current_price": 80.0}},
        posts=[fresh_post],
        model_name="test",
        prompt_overrides=None,
        dataset_snapshot={"posts": []},
        extraction_model="test",
        reasoning_model="test",
        risk_profile="moderate",
        secret_trace={},
        sentiment_results={"QQQ": {"directional_score": 0.7, "confidence": 0.85}},
        per_symbol_counts={"QQQ": 1},
        price_context={
            "technical_indicators_qqq": {"atr_14_pct": 1.2},
            "technical_indicators_tqqq": {"atr_14_pct": 3.6},
        },
    )

    recs = captured["recommendations"]
    assert len(recs) == 1
    assert recs[0]["has_fresh_news"] is True
    assert recs[0]["execution_atr_pct"] == pytest.approx(3.6)


# ── F4: Leverage-adjusted volatility sizing ───────────────────────────────────


def test_f4_vol_normalized_amount_scales_inversely_with_leverage():
    one_x = _compute_vol_normalized_amount(1000.0, "MEDIUM", 1.0, leverage="1x")
    three_x = _compute_vol_normalized_amount(1000.0, "MEDIUM", 1.0, leverage="3x")
    assert one_x == pytest.approx(1000.0)
    assert three_x == pytest.approx(333.33)

    # Direct execution_atr_pct (3.0% on 3x TQQQ) must NOT double-divide by leverage
    exec_atr = _compute_vol_normalized_amount(
        1000.0, "MEDIUM", 1.0, leverage="3x", execution_atr_pct=3.0
    )
    assert exec_atr == pytest.approx(333.33)

    # Higher ATR still scales 1/3 properly without hitting the 1x 0.25x floor prematurely
    one_x_hi_atr = _compute_vol_normalized_amount(1000.0, "MEDIUM", 2.0, leverage="1x")
    three_x_hi_atr = _compute_vol_normalized_amount(1000.0, "MEDIUM", 2.0, leverage="3x")
    assert one_x_hi_atr == pytest.approx(500.0)
    assert three_x_hi_atr == pytest.approx(166.67)


def test_f4_process_signals_3x_opens_one_third_notional_of_1x(db_session, monkeypatch):
    _seed_config(db_session, paper_trade_amount=1000.0)
    _patch_market_open(monkeypatch)

    actions = process_signals(
        db=db_session,
        recommendations=[
            {
                "underlying": "QQQ",
                "execution_ticker": "TQQQ",
                "signal_type": "LONG",
                "leverage": "3x",
                "conviction_level": "MEDIUM",
                "trading_type": "SWING",
                "holding_minutes": 720,
                "atr_pct": 2.0,
            }
        ],
        quotes_by_symbol={"QQQ": {"current_price": 500.0}, "TQQQ": {"current_price": 80.0}},
        request_id="req-f4-3x",
        trade_amount=1000.0,
    )

    assert actions[0]["action"] == "opened"
    assert actions[0]["amount"] == pytest.approx(166.67)


# ── F5: Clean INVERSE_ETF_MAP & conflict detection ────────────────────────────


def test_f5_inverse_etf_map_and_single_stock_conflict_detection():
    assert INVERSE_ETF_MAP["QQQ"] == "PSQ"
    assert INVERSE_ETF_MAP["XLF"] == "SEF"
    assert INVERSE_ETF_MAP["TSLA"] == "TSLS"
    assert INVERSE_ETF_MAP["NVDA"] == "NVDS"
    assert "XLE" not in INVERSE_ETF_MAP
    for unmapped in ("AAPL", "AMD", "MSFT", "GOOGL", "META", "INTC", "AVGO", "SMCI"):
        assert unmapped not in INVERSE_ETF_MAP

    broker = MagicMock()
    broker.get_positions.return_value = [{"symbol": "TSLA", "qty": "5", "side": "long", "market_value": "1200"}]
    conflict_tsls = _has_conflicting_live_position(broker, "TSLS", "LONG")
    assert conflict_tsls is not None
    assert conflict_tsls["symbol"] == "TSLA"

    broker.get_positions.return_value = [{"symbol": "TSLS", "qty": "10", "side": "long", "market_value": "200"}]
    conflict_tsla = _has_conflicting_live_position(broker, "TSLA", "LONG")
    assert conflict_tsla is not None
    assert conflict_tsla["symbol"] == "TSLS"


# ── F6: 60s Active-Hours Price/Stop Monitor Loop ──────────────────────────────


def test_f6_check_open_positions_stops_bypasses_cooldown_and_isolates_errors(db_session, monkeypatch):
    _seed_config(
        db_session,
        alpaca_execution_mode="paper",
        stop_loss_pct=2.0,
        take_profit_pct=5.0,
        trailing_warmup_minutes=30,
    )
    pos_sl = _open_pos(
        db_session, underlying="QQQ", execution_ticker="QQQ", entry_price=100.0, entered_min_ago=5
    )
    pos_trail = _open_pos(
        db_session,
        underlying="SPY",
        execution_ticker="SPY",
        entry_price=100.0,
        entered_min_ago=60,
        trailing_stop_price=101.0,
        best_price_seen=102.0,
    )
    pos_err = _open_pos(
        db_session, underlying="USO", execution_ticker="USO", entry_price=100.0, entered_min_ago=60
    )

    # Simulate an entry 1 minute ago in _last_order_times (would block _dispatch_alpaca_orders)
    pt._last_order_times["QQQ"] = datetime.now(timezone.utc) - timedelta(minutes=1)

    alpaca_calls = []
    monkeypatch.setattr(
        "services.alpaca_broker.maybe_execute_alpaca_order",
        lambda db, trade, event, cfg: alpaca_calls.append((trade.execution_ticker, event)),
    )

    class FakePriceClient:
        def get_realtime_quote(self, sym):
            if sym == "QQQ":
                return {"current_price": 97.5}   # -2.5% -> stop_loss_hit
            if sym == "SPY":
                return {"current_price": 104.0}  # favorable move -> ratchet trailing stop
            raise RuntimeError("transient yfinance timeout")

    actions = check_open_positions_stops(
        db_session, price_client=FakePriceClient(), check_market_hours=False
    )

    db_session.refresh(pos_sl)
    db_session.refresh(pos_trail)
    db_session.refresh(pos_err)

    assert pos_sl.exited_at is not None
    assert pos_sl.close_reason == "stop_loss_hit"
    assert ("QQQ", "close") in alpaca_calls  # bypassed 30-min _last_order_times cooldown
    assert pos_trail.exited_at is None
    assert pos_trail.best_price_seen == pytest.approx(104.0)
    assert pos_trail.trailing_stop_price > 101.0
    assert pos_err.exited_at is None  # error on USO did not abort QQQ/SPY
    assert any(a["reason"] == "stop_loss_hit" for a in actions)


def test_f6_check_open_positions_stops_respects_market_hours_gate(db_session, monkeypatch):
    _seed_config(db_session, allow_extended_hours_trading=False)
    _open_pos(db_session, underlying="QQQ", execution_ticker="QQQ", entry_price=100.0)
    monkeypatch.setattr("services.alpaca_broker._is_regular_market_hours_now", lambda: False)
    monkeypatch.setattr("services.alpaca_broker._is_extended_hours_now", lambda cfg=None: False)

    fake_client = MagicMock()
    actions = check_open_positions_stops(db_session, price_client=fake_client, check_market_hours=True)
    assert actions == []
    fake_client.get_realtime_quote.assert_not_called()


def test_f6_main_registers_60s_stop_monitor_loop():
    import main as app_main

    assert app_main.STOP_MONITOR_INTERVAL_SECONDS == 60
    assert callable(app_main._stop_monitor_scheduler_loop)


# ── F7: Alpaca bracket/OTO orders, child cancel on close, mode-aware polling ─


def test_f7_place_order_serializes_bracket_oto_and_extended_hours(monkeypatch):
    broker = AlpacaBroker("key", "secret", mode="paper")
    sent_payloads = []
    monkeypatch.setattr(broker, "_post", lambda path, payload: sent_payloads.append(payload) or {"id": "o1", "status": "accepted"})

    broker.place_order(
        symbol="SPY",
        side="buy",
        qty=2.0,
        order_type="market",
        order_class="bracket",
        stop_loss={"stop_price": 490.123},
        take_profit={"limit_price": 515.678},
    )
    assert sent_payloads[-1]["order_class"] == "bracket"
    assert sent_payloads[-1]["qty"] == "2"
    assert "notional" not in sent_payloads[-1]
    assert sent_payloads[-1]["stop_loss"] == {"stop_price": "490.12"}
    assert sent_payloads[-1]["take_profit"] == {"limit_price": "515.68"}

    broker.place_order(
        symbol="SPY",
        side="buy",
        qty=2.0,
        order_type="market",
        order_class="oto",
        stop_loss={"stop_price": 490.0},
    )
    assert sent_payloads[-1]["order_class"] == "oto"
    assert "take_profit" not in sent_payloads[-1]

    broker.place_order(
        symbol="SPY",
        side="buy",
        qty=2.0,
        limit_price=500.0,
        extended_hours=True,
        order_class="bracket",
        stop_loss={"stop_price": 490.0},
        take_profit={"limit_price": 515.0},
    )
    assert "order_class" not in sent_payloads[-1]
    assert "stop_loss" not in sent_payloads[-1]
    assert "take_profit" not in sent_payloads[-1]


def test_f7_oto_when_tp_zero_and_422_fallback_and_close_cancels_child_legs(db_session, monkeypatch):
    cfg = _seed_config(
        db_session,
        alpaca_execution_mode="paper",
        tracked_symbols=["QQQ"],
        stop_loss_pct=2.0,
        take_profit_pct=0.0,
    )
    trade = PaperTrade(
        underlying="QQQ",
        execution_ticker="QQQ",
        signal_type="LONG",
        leverage="1x",
        market_session="open",
        amount=500.0,
        shares=1.5,
        entry_price=300.0,
        entered_at=datetime.now(timezone.utc),
        analysis_request_id="req-f7-oto",
    )
    db_session.add(trade)
    db_session.commit()

    calls = []

    class BracketFallbackBroker:
        mode = "paper"

        def __init__(self):
            self.cancelled = []
            self.avail_after_cancel = False
            self.opened = False

        def get_position(self, sym):
            if not self.opened:
                return None
            return {
                "qty": "1",
                "side": "long",
                "market_value": "300.0",
                "available_shares": "1" if self.avail_after_cancel else "0",
            }

        def get_account(self):
            return {"equity": "50000", "buying_power": "25000"}

        def get_pending_orders(self):
            return [{"id": "child-sl-1", "symbol": "QQQ", "side": "sell", "type": "stop"}]

        def cancel_order(self, order_id):
            self.cancelled.append(order_id)
            self.avail_after_cancel = True

        def place_order(self, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1 and kwargs.get("order_class") == "oto":
                class _FakeHTTP422Error(Exception):
                    def __init__(self):
                        super().__init__("422 unprocessable")
                        self.response = SimpleNamespace(status_code=422)

                raise _FakeHTTP422Error()
            if kwargs.get("side") == "buy":
                self.opened = True
            return {"id": f"ord-{len(calls)}", "status": "accepted", "qty": kwargs.get("qty")}

    broker = BracketFallbackBroker()
    monkeypatch.setattr("services.alpaca_broker.get_broker_from_keychain", lambda mode=None: broker)
    monkeypatch.setattr("services.alpaca_broker._is_extended_hours_now", lambda c=None: False)
    monkeypatch.setattr("services.alpaca_broker._is_regular_market_hours_now", lambda: True)
    monkeypatch.setattr("services.alpaca_broker._check_circuit_breakers", lambda *a, **k: None)
    monkeypatch.setattr("services.alpaca_broker._time.sleep", lambda s: None)

    maybe_execute_alpaca_order(db_session, trade, "open", cfg)
    assert len(calls) == 2
    assert calls[0]["order_class"] == "oto"
    assert calls[0]["stop_loss"] == {"stop_price": "294.00"}
    assert "take_profit" not in calls[0]
    # 422 triggered immediate fallback to regular notional order
    assert "order_class" not in calls[1]
    assert calls[1]["notional"] == 500.0

    # Now close: available_shares starts at 0 due to child leg -> cancels child-sl-1 -> retries & closes
    maybe_execute_alpaca_order(db_session, trade, "close", cfg)
    assert broker.cancelled == ["child-sl-1"]
    assert calls[-1]["side"] == "sell"
    assert calls[-1]["qty"] == 1.0


def test_f7_poll_and_reconcile_respect_configured_mode(db_session, monkeypatch):
    cfg = _seed_config(db_session, alpaca_execution_mode="paper")
    db_session.add(
        AlpacaOrder(
            paper_trade_id=1,
            alpaca_order_id="paper-ord-1",
            client_order_id="c-paper-1",
            symbol="QQQ",
            side="buy",
            qty=1.0,
            order_type="market",
            time_in_force="day",
            status="accepted",
            trading_mode="paper",
        )
    )
    db_session.add(
        AlpacaOrder(
            paper_trade_id=2,
            alpaca_order_id="live-ord-1",
            client_order_id="c-live-1",
            symbol="SPY",
            side="buy",
            qty=1.0,
            order_type="market",
            time_in_force="day",
            status="accepted",
            trading_mode="live",
        )
    )
    db_session.commit()

    seen_modes = []
    polled_ids = []

    class ModeBroker:
        def __init__(self, mode):
            self.mode = mode

        def get_order(self, oid):
            polled_ids.append(oid)
            return {"id": oid, "status": "filled", "filled_qty": "1", "filled_avg_price": "300"}

        def get_positions(self):
            return []

    def _get_broker(mode="paper"):
        seen_modes.append(mode)
        return ModeBroker(mode)

    monkeypatch.setattr("services.alpaca_broker.get_broker_from_keychain", _get_broker)

    updated = poll_unfilled_orders(db_session)
    assert updated == 1
    assert seen_modes == ["paper"]
    assert polled_ids == ["paper-ord-1"]  # live-ord-1 ignored in paper mode

    # Add an un-filled paper order not in Alpaca positions -> reconcile marks orphan in paper mode
    orphan_row = AlpacaOrder(
        paper_trade_id=3,
        alpaca_order_id="paper-orphan-1",
        client_order_id="c-paper-orphan",
        symbol="NVDA",
        side="buy",
        qty=1.0,
        order_type="market",
        time_in_force="day",
        status="accepted",
        trading_mode="paper",
    )
    db_session.add(orphan_row)
    db_session.commit()

    reconcile_on_startup(db_session)
    db_session.refresh(orphan_row)
    assert seen_modes == ["paper", "paper"]
    assert orphan_row.is_orphan is True

    # Mode "off" returns early without touching broker
    cfg.alpaca_execution_mode = "off"
    db_session.commit()
    assert poll_unfilled_orders(db_session) == 0
    reconcile_on_startup(db_session)
    assert seen_modes == ["paper", "paper"]


def test_f7_tiny_price_separation_and_extended_hours_fall_back_to_regular_order(db_session, monkeypatch):
    cfg = _seed_config(
        db_session,
        alpaca_execution_mode="paper",
        tracked_symbols=["QQQ"],
        allow_extended_hours_trading=True,
        stop_loss_pct=2.0,
        take_profit_pct=3.0,
    )
    # entry_price=0.20 -> 2% stop = 0.196 -> round(..., 2) = 0.20 (< $0.01 separation)
    trade = PaperTrade(
        underlying="QQQ",
        execution_ticker="QQQ",
        signal_type="LONG",
        leverage="1x",
        market_session="open",
        amount=10.0,
        shares=50.0,
        entry_price=0.20,
        entered_at=datetime.now(timezone.utc),
        analysis_request_id="req-f7-tiny-sep",
    )
    db_session.add(trade)
    db_session.commit()

    calls = []
    broker = MagicMock()
    broker.mode = "paper"
    broker.get_position.return_value = None
    broker.get_account.return_value = {"equity": "50000", "buying_power": "25000"}
    broker.place_order.side_effect = lambda **kw: calls.append(kw) or {"id": f"o-{len(calls)}", "status": "accepted"}

    monkeypatch.setattr("services.alpaca_broker.get_broker_from_keychain", lambda mode=None: broker)
    monkeypatch.setattr("services.alpaca_broker._check_circuit_breakers", lambda *a, **k: None)

    # Regular hours with < $0.01 stop separation -> regular notional order (no order_class)
    monkeypatch.setattr("services.alpaca_broker._is_extended_hours_now", lambda c=None: False)
    monkeypatch.setattr("services.alpaca_broker._is_regular_market_hours_now", lambda: True)
    maybe_execute_alpaca_order(db_session, trade, "open", cfg)
    assert "order_class" not in calls[-1]
    assert calls[-1]["notional"] == 10.0

    # Extended hours with whole-share price -> regular limit qty order (no order_class)
    trade.entry_price = 300.0
    trade.amount = 500.0
    db_session.commit()
    monkeypatch.setattr("services.alpaca_broker._is_extended_hours_now", lambda c=None: True)
    maybe_execute_alpaca_order(db_session, trade, "open", cfg)
    assert "order_class" not in calls[-1]
    assert calls[-1]["extended_hours"] is True
    assert calls[-1]["order_type"] == "limit"


# ── Iteration 2 Remediation Regression Tests ──────────────────────────────────


def test_r2_f5_bucket_map_1x_bull_and_conflict_detection_uses_signal_type():
    from services.trading_instruments import build_ticker_bucket_map

    bucket_map = build_ticker_bucket_map()
    assert bucket_map["QQQ"] == ("QQQ", "bull")
    assert bucket_map["SPY"] == ("SPY", "bull")
    assert bucket_map["USO"] == ("USO", "bull")
    assert bucket_map["IBIT"] == ("BITO", "bull")
    assert bucket_map["BITU"] == ("BITO", "bull")
    assert bucket_map["BITI"] == ("BITO", "bear")

    broker = MagicMock()
    # Live TQQQ (long) + incoming QQQ LONG -> NOT a conflict
    broker.get_positions.return_value = [{"symbol": "TQQQ", "qty": "5", "side": "long", "market_value": "400"}]
    assert _has_conflicting_live_position(broker, "QQQ", "LONG") is None

    # Live PSQ (long) + incoming QQQ LONG -> IS a conflict (PSQ)
    broker.get_positions.return_value = [{"symbol": "PSQ", "qty": "10", "side": "long", "market_value": "200"}]
    c_psq = _has_conflicting_live_position(broker, "QQQ", "LONG")
    assert c_psq is not None and c_psq["symbol"] == "PSQ"

    # Live BITU (long) + incoming IBIT LONG -> NOT a conflict
    broker.get_positions.return_value = [{"symbol": "BITU", "qty": "5", "side": "long", "market_value": "200"}]
    assert _has_conflicting_live_position(broker, "IBIT", "LONG") is None

    # Live BITI (long) + incoming IBIT LONG -> IS a conflict (BITI)
    broker.get_positions.return_value = [{"symbol": "BITI", "qty": "5", "side": "long", "market_value": "200"}]
    c_biti = _has_conflicting_live_position(broker, "IBIT", "LONG")
    assert c_biti is not None and c_biti["symbol"] == "BITI"

    # Live QQQ (short) + incoming TQQQ LONG -> IS a conflict (QQQ)
    broker.get_positions.return_value = [{"symbol": "QQQ", "qty": "2", "side": "short", "market_value": "1000"}]
    c_qqq_short = _has_conflicting_live_position(broker, "TQQQ", "LONG")
    assert c_qqq_short is not None and c_qqq_short["symbol"] == "QQQ"


def test_r2_f3_persistence_symbol_has_fresh_news_word_boundary_matching(db_session):
    cfg = _seed_config(db_session)
    now = datetime.now(timezone.utc)
    svc = PersistenceService(_L)

    # Contains "ai" inside "said"/"wait", "fed" inside "briefed", "eth" inside "whether"
    unrelated = SimpleNamespace(
        title="Local mayor said wait for rain on Tuesday",
        summary="Governor briefed reporters on whether storm continues.",
        content="",
        description="",
        published_date=now - timedelta(minutes=10),
    )
    assert svc._symbol_has_fresh_news(db_session, "QQQ", [unrelated], {}, cfg, now) is False
    assert svc._symbol_has_fresh_news(db_session, "SPY", [unrelated], {}, cfg, now) is False
    assert svc._symbol_has_fresh_news(db_session, "IBIT", [unrelated], {}, cfg, now) is False

    # Actual word-boundary token "AI" still matches QQQ
    relevant = SimpleNamespace(
        title="AI server spending surges in Q3",
        summary="",
        content="",
        description="",
        published_date=now - timedelta(minutes=10),
    )
    assert svc._symbol_has_fresh_news(db_session, "QQQ", [relevant], {}, cfg, now) is True


def test_r2_f5_f7_remapped_inverse_open_and_close_symmetry(db_session, monkeypatch):
    cfg = _seed_config(
        db_session,
        alpaca_execution_mode="paper",
        alpaca_allow_short_selling=False,
        tracked_symbols=["NVDA", "XLE"],
    )
    trade = PaperTrade(
        underlying="NVDA",
        execution_ticker="NVDA",
        signal_type="SHORT",
        leverage="1x",
        market_session="open",
        amount=100.0,
        shares=5.0,
        entry_price=20.0,
        entered_at=datetime.now(timezone.utc),
        analysis_request_id="req-r2-remap",
    )
    db_session.add(trade)
    db_session.commit()

    get_pos_calls = []
    order_calls = []

    class RemapBroker:
        mode = "paper"

        def __init__(self):
            self.has_nvds = False

        def get_position(self, sym):
            get_pos_calls.append(sym)
            if sym == "NVDS" and self.has_nvds:
                return {"qty": "5", "side": "long", "market_value": "100.0", "available_shares": "5"}
            return None

        def get_account(self):
            return {"equity": "50000", "buying_power": "25000"}

        def place_order(self, **kwargs):
            order_calls.append(kwargs)
            if kwargs["symbol"] == "NVDS" and kwargs["side"] == "buy":
                self.has_nvds = True
            elif kwargs["symbol"] == "NVDS" and kwargs["side"] == "sell":
                self.has_nvds = False
            return {"id": f"ord-{len(order_calls)}", "status": "accepted", "qty": kwargs.get("qty")}

    broker = RemapBroker()
    monkeypatch.setattr("services.alpaca_broker.get_broker_from_keychain", lambda mode=None: broker)
    monkeypatch.setattr("services.alpaca_broker._is_extended_hours_now", lambda c=None: False)
    monkeypatch.setattr("services.alpaca_broker._is_regular_market_hours_now", lambda: True)
    monkeypatch.setattr("services.alpaca_broker._check_circuit_breakers", lambda *a, **k: None)

    maybe_execute_alpaca_order(db_session, trade, "open", cfg)
    assert get_pos_calls[-1] == "NVDS"
    assert len(order_calls) == 1
    assert order_calls[0]["symbol"] == "NVDS"
    assert order_calls[0]["side"] == "buy"
    assert "order_class" not in order_calls[0]  # remapped_to_inverse price-mismatch guard

    maybe_execute_alpaca_order(db_session, trade, "close", cfg)
    assert get_pos_calls[-1] == "NVDS"
    assert len(order_calls) == 2
    assert order_calls[1]["symbol"] == "NVDS"
    assert order_calls[1]["side"] == "sell"
    assert order_calls[1]["qty"] == 5.0

    # Unmapped short on XLE with allow_short=False still logs error and submits 0 orders
    xle_trade = PaperTrade(
        underlying="XLE",
        execution_ticker="XLE",
        signal_type="SHORT",
        leverage="1x",
        market_session="open",
        amount=100.0,
        shares=1.0,
        entry_price=100.0,
        entered_at=datetime.now(timezone.utc),
        analysis_request_id="req-r2-xle",
    )
    db_session.add(xle_trade)
    db_session.commit()
    maybe_execute_alpaca_order(db_session, xle_trade, "open", cfg)
    assert len(order_calls) == 2
    err = db_session.query(AlpacaOrder).filter(AlpacaOrder.paper_trade_id == xle_trade.id).one()
    assert err.status == "error"
    assert "no inverse ETF mapped for XLE" in (err.error_message or "")


def test_r2_f4_3x_min_initial_scales_on_default_100_base_and_rounds_2_decimals(db_session, monkeypatch):
    _seed_config(db_session, paper_trade_amount=100.0, reentry_cooldown_minutes=0)
    _patch_market_open(monkeypatch)
    now = datetime.now(timezone.utc)

    # Bypass 3-run confirmation streak for both tickers
    for sym in ("QQQ", "SPY"):
        pt._update_confirmation_streak(sym, "LONG", now)
        pt._update_confirmation_streak(sym, "LONG", now)

    actions = process_signals(
        db=db_session,
        recommendations=[
            {
                "underlying": "QQQ",
                "execution_ticker": "QQQ",
                "signal_type": "LONG",
                "leverage": "1x",
                "conviction_level": "MEDIUM",
                "trading_type": "SWING",
                "holding_minutes": 720,
                "atr_pct": 1.0,
            },
            {
                "underlying": "SPY",
                "execution_ticker": "SPXL",
                "signal_type": "LONG",
                "leverage": "3x",
                "conviction_level": "MEDIUM",
                "trading_type": "SWING",
                "holding_minutes": 720,
                "atr_pct": 1.0,
            },
        ],
        quotes_by_symbol={"QQQ": {"current_price": 400.0}, "SPY": {"current_price": 500.0}, "SPXL": {"current_price": 100.0}},
        request_id="req-r2-f4-100",
        trade_amount=100.0,
    )
    by_sym = {a["underlying"]: a for a in actions}
    assert by_sym["QQQ"]["amount"] == pytest.approx(100.0)
    assert by_sym["SPY"]["amount"] == pytest.approx(33.33)

    # High ATR (5.0%) on $100 base: 1x hits $50 floor, 3x hits $16.67 (50/3)
    pt._cron_overlap_keys.clear()
    pt._cron_overlap_underlying_keys.clear()
    db_session.query(PaperTrade).delete()
    db_session.commit()
    for sym in ("QQQ", "SPY"):
        pt._update_confirmation_streak(sym, "LONG", now)
        pt._update_confirmation_streak(sym, "LONG", now)

    hi_atr_actions = process_signals(
        db=db_session,
        recommendations=[
            {
                "underlying": "QQQ",
                "execution_ticker": "QQQ",
                "signal_type": "LONG",
                "leverage": "1x",
                "conviction_level": "MEDIUM",
                "trading_type": "SWING",
                "holding_minutes": 720,
                "atr_pct": 5.0,
            },
            {
                "underlying": "SPY",
                "execution_ticker": "SPXL",
                "signal_type": "LONG",
                "leverage": "3x",
                "conviction_level": "MEDIUM",
                "trading_type": "SWING",
                "holding_minutes": 720,
                "atr_pct": 5.0,
            },
        ],
        quotes_by_symbol={"QQQ": {"current_price": 400.0}, "SPY": {"current_price": 500.0}, "SPXL": {"current_price": 100.0}},
        request_id="req-r2-f4-hiatr",
        trade_amount=100.0,
    )
    hi_by_sym = {a["underlying"]: a for a in hi_atr_actions}
    assert hi_by_sym["QQQ"]["amount"] == pytest.approx(50.0)
    assert hi_by_sym["SPY"]["amount"] == pytest.approx(16.67)


def test_r2_f6_check_open_positions_stops_queries_execution_ticker_atr_first(db_session):
    _seed_config(db_session, stop_loss_pct=2.0, take_profit_pct=5.0, trailing_warmup_minutes=30)
    pos = _open_pos(
        db_session,
        underlying="QQQ",
        execution_ticker="TQQQ",
        leverage="3x",
        entry_price=100.0,
        entered_min_ago=60,
    )

    queried_ti = []

    class ExecATRClient:
        def get_realtime_quote(self, sym):
            return {"current_price": 96.0}  # -4.0%

        def compute_technical_indicators(self, sym, db):
            queried_ti.append(sym)
            if sym == "TQQQ":
                return {"atr_14_pct": 4.5}  # 4.5 * 1.5 = 6.75 -> clamped max 5.0% stop
            return {"atr_14_pct": 1.5}      # 1.5 * 1.5 = 2.25% (would falsely stop out!)

    actions = check_open_positions_stops(db_session, price_client=ExecATRClient(), check_market_hours=False)
    db_session.refresh(pos)
    assert queried_ti == ["TQQQ"]
    assert pos.exited_at is None
    assert actions == []

    # Fallback: if TQQQ indicators are missing, scale QQQ ATR (1.5%) * 3 = 4.5% -> max 5.0% stop
    queried_ti.clear()

    class FallbackATRClient:
        def get_realtime_quote(self, sym):
            return {"current_price": 96.0}  # -4.0%

        def compute_technical_indicators(self, sym, db):
            queried_ti.append(sym)
            if sym == "TQQQ":
                return {}
            return {"atr_14_pct": 1.5}

    actions_fb = check_open_positions_stops(db_session, price_client=FallbackATRClient(), check_market_hours=False)
    db_session.refresh(pos)
    assert queried_ti == ["TQQQ", "QQQ"]
    assert pos.exited_at is None
    assert actions_fb == []


def test_r2_f7_limit_order_422_fallback_resets_to_market_notional(db_session, monkeypatch):
    cfg = _seed_config(
        db_session,
        alpaca_execution_mode="paper",
        alpaca_order_type="limit",
        tracked_symbols=["QQQ"],
        stop_loss_pct=2.0,
        take_profit_pct=3.0,
    )
    trade = PaperTrade(
        underlying="QQQ",
        execution_ticker="QQQ",
        signal_type="LONG",
        leverage="1x",
        market_session="open",
        amount=500.0,
        shares=1.5,
        entry_price=300.0,
        entered_at=datetime.now(timezone.utc),
        analysis_request_id="req-r2-limit-fb",
    )
    db_session.add(trade)
    db_session.commit()

    calls = []

    class Limit422Broker:
        mode = "paper"

        def get_position(self, sym):
            return None

        def get_account(self):
            return {"equity": "50000", "buying_power": "25000"}

        def place_order(self, **kwargs):
            calls.append(kwargs)
            if kwargs.get("order_class") == "bracket":
                err = Exception("422 unprocessable")
                err.response = SimpleNamespace(status_code=422)
                raise err
            return {"id": "ord-fb", "status": "accepted"}

    monkeypatch.setattr("services.alpaca_broker.get_broker_from_keychain", lambda mode=None: Limit422Broker())
    monkeypatch.setattr("services.alpaca_broker._is_extended_hours_now", lambda c=None: False)
    monkeypatch.setattr("services.alpaca_broker._is_regular_market_hours_now", lambda: True)
    monkeypatch.setattr("services.alpaca_broker._check_circuit_breakers", lambda *a, **k: None)

    maybe_execute_alpaca_order(db_session, trade, "open", cfg)
    assert len(calls) == 2
    assert calls[0]["order_class"] == "bracket"
    assert calls[0]["order_type"] == "limit"
    assert calls[1]["notional"] == 500.0
    assert calls[1]["qty"] is None
    assert calls[1]["order_type"] == "market"
    assert calls[1]["limit_price"] is None


def test_r2_f7_sync_alpaca_fill_updates_shares_and_amount_at_same_price(db_session):
    from services.alpaca_broker import _sync_alpaca_fill_to_paper_trade

    pt_row = PaperTrade(
        underlying="QQQ",
        execution_ticker="QQQ",
        signal_type="LONG",
        leverage="1x",
        market_session="open",
        amount=250.0,
        shares=2.5,
        entry_price=100.0,
        entered_at=datetime.now(timezone.utc),
        analysis_request_id="req-r2-sync",
    )
    db_session.add(pt_row)
    db_session.commit()

    order = SimpleNamespace(
        paper_trade_id=pt_row.id,
        side="buy",
        filled_avg_price=100.0,
        filled_qty=2.0,
        filled_at=datetime.now(timezone.utc),
    )
    _sync_alpaca_fill_to_paper_trade(db_session, order)
    db_session.refresh(pt_row)
    assert pt_row.shares == pytest.approx(2.0)
    assert pt_row.amount == pytest.approx(200.0)


def test_r2_f2_thesis_upgrade_on_old_trailing_position_keeps_future_window(db_session, monkeypatch):
    _seed_config(db_session)
    _patch_market_open(monkeypatch)
    now = datetime.now(timezone.utc)

    pos = _open_pos(
        db_session,
        underlying="NVDA",
        execution_ticker="NVDA",
        entry_price=100.0,
        entered_min_ago=10 * 24 * 60,  # 10 days ago
        conviction_level="MEDIUM",
        trading_type="SWING",
        trailing_stop_price=101.0,
        best_price_seen=104.0,
        window_minutes=999 * 24 * 60,
    )

    actions = process_signals(
        db=db_session,
        recommendations=[
            {
                "underlying": "NVDA",
                "execution_ticker": "NVDA",
                "signal_type": "LONG",
                "leverage": "1x",
                "conviction_level": "HIGH",
                "trading_type": "POSITION",
                "holding_minutes": 720,
                "has_fresh_news": False,
            }
        ],
        quotes_by_symbol={"NVDA": {"current_price": 101.5}},
        request_id="req-r2-f2-old-upgrade",
        trade_amount=1000.0,
    )
    db_session.refresh(pos)
    assert pos.trailing_stop_price is None
    assert pos.best_price_seen is None
    assert pos.holding_window_until is not None
    assert pos.holding_window_until.replace(tzinfo=timezone.utc) > now
    assert actions[0]["reason"] == "window_reset"
