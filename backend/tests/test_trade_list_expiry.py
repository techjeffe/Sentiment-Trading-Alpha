"""Watchlist rows expire after data_retention.trade_list_days (issue #79)."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database.models import Base, TradingOpportunity
from routers import trade_list as tl


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[TradingOpportunity.__table__])
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def _add(db, symbol, status="watchlist", added_days=0, analyzed_days=None):
    db.add(TradingOpportunity(
        symbol=symbol, score=50, sentiment="bullish", status=status,
        added_at=_now() - timedelta(days=added_days),
        analyzed_at=None if analyzed_days is None else _now() - timedelta(days=analyzed_days),
    ))
    db.commit()


def _live(db):
    return {o.symbol for o in db.query(TradingOpportunity).filter(tl._not_expired()).all()}


def test_stale_watchlist_hidden_fresh_kept(db):
    _add(db, "OLD", added_days=60)
    _add(db, "NEW", added_days=1)
    assert _live(db) == {"NEW"}


def test_reanalysis_keeps_item_alive(db):
    _add(db, "RE", added_days=60, analyzed_days=1)
    assert _live(db) == {"RE"}


def test_non_watchlist_rows_never_expire(db):
    _add(db, "CLOSED", status="closed", added_days=400)
    assert _live(db) == {"CLOSED"}


def test_zero_days_disables_expiry(db, monkeypatch):
    from config import logic_loader
    cfg = logic_loader.get_logic_config()
    monkeypatch.setitem(cfg["data_retention"], "trade_list_days", 0)
    _add(db, "OLD", added_days=60)
    assert tl._expiry_cutoff() is None
    assert _live(db) == {"OLD"}
