"""A fallback LLM may manage positions but never open or add to them."""

import asyncio

from services import llm_provenance


def test_no_headers_means_nothing_recorded():
    llm_provenance.start()
    llm_provenance.record({})
    llm_provenance.record(None)
    assert llm_provenance.summary() == []


def test_off_when_no_primary_backends(monkeypatch):
    monkeypatch.delenv("LLM_PRIMARY_BACKENDS", raising=False)
    monkeypatch.setattr(llm_provenance, "_L", {})
    llm_provenance.start()
    llm_provenance.record({"x-llm-backend": "cloud", "x-llm-model": "m"})
    assert llm_provenance.summary() == [("cloud", "m", 1, False)]


def test_non_primary_backend_is_fallback_across_threads(monkeypatch):
    monkeypatch.setenv("LLM_PRIMARY_BACKENDS", "main-gpu, laptop")

    async def run():
        llm_provenance.start()
        await asyncio.gather(*[
            asyncio.to_thread(llm_provenance.record, {"x-llm-backend": b, "x-llm-model": "m"})
            for b in ("main-gpu", "main-gpu", "cloud")
        ])
        return llm_provenance.summary()

    assert asyncio.run(run()) == [("cloud", "m", 1, True), ("main-gpu", "m", 2, False)]


# ── process_signals with allow_new_positions=False ──────────────────────

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import services.paper_trading as pt
from database.models import AppConfig, Base, PaperTrade


@pytest.fixture()
def db(monkeypatch):
    for cache in (pt._cron_overlap_keys, pt._cron_overlap_underlying_keys, pt._last_order_times, pt._confirmation_streaks):
        cache.clear()
    monkeypatch.setattr(pt, "market_status", lambda allow_extended_hours=True: {
        "status": "open", "open": True, "tradeable": True, "session": "open", "label": "Market Open"})
    monkeypatch.setitem(pt._L, "entry_confirmation", {"enabled": False})
    monkeypatch.setitem(pt._L, "opening_range", {"enabled": False})
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    session.add(AppConfig(id=1, tracked_symbols=["USO"], custom_symbols=[], paper_trade_amount=1000.0))
    session.commit()
    yield session
    session.close()


def _signal(direction):
    return {"underlying": "USO", "execution_ticker": "USO", "signal_type": direction, "leverage": "1x",
            "conviction_level": "HIGH", "trading_type": "SWING", "holding_minutes": 240, "atr_pct": 0.0}


def _run(db, direction, allow, request_id="r1", price=100.0, **extra):
    quotes = {"USO": {"current_price": price, "session": "open"}}
    return pt.process_signals(db=db, recommendations=[{**_signal(direction), **extra}], quotes_by_symbol=quotes,
                              request_id=request_id, allow_new_positions=allow)


def _existing_long(db, amount):
    now = datetime.now(timezone.utc)
    trade = PaperTrade(underlying="USO", execution_ticker="USO", signal_type="LONG", leverage="1x",
                       market_session="open", amount=amount, shares=amount / 100.0, entry_price=100.0,
                       entered_at=now - timedelta(hours=6), analysis_request_id="seed",
                       conviction_level="HIGH", trading_type="SWING", holding_period_hours=4,
                       holding_window_until=now + timedelta(hours=2))
    db.add(trade)
    db.commit()
    return trade


def test_primary_backend_opens_a_position(db):
    _run(db, "LONG", allow=True)
    assert db.query(PaperTrade).count() == 1


def test_fallback_does_not_open_a_position(db):
    actions = _run(db, "LONG", allow=False)
    assert db.query(PaperTrade).count() == 0
    assert any(a.get("reason") == "fallback_llm_manage_only" for a in actions)


def test_fallback_does_not_add_to_a_position(db):
    trade = _existing_long(db, amount=50.0)
    _run(db, "LONG", allow=False, price=100.5, has_fresh_news=True)
    db.refresh(trade)
    assert trade.amount == 50.0 and trade.exited_at is None


def test_primary_backend_adds_to_a_position(db):
    trade = _existing_long(db, amount=50.0)
    _run(db, "LONG", allow=True, price=100.5, has_fresh_news=True)
    db.refresh(trade)
    assert trade.amount > 50.0


def test_fallback_still_closes_but_does_not_reverse(db, monkeypatch):
    monkeypatch.setattr(pt, "_flip_should_early_close", lambda *a, **k: True)
    trade = _existing_long(db, amount=1000.0)
    _run(db, "SHORT", allow=False)
    db.refresh(trade)
    assert trade.exited_at is not None
    assert db.query(PaperTrade).filter(PaperTrade.exited_at.is_(None)).count() == 0
