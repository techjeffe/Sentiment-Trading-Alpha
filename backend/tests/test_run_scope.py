"""Ticker-scoped (Trade List) runs must never be treated as the latest portfolio run."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database.models import AnalysisResult, Base
from services.analysis.hysteresis_service import HysteresisService
from services.analysis.persistence_service import PersistenceService
from database.run_scope import portfolio_runs, ticker_runs


def _db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _add(db, rid, minutes_ago, source, symbols):
    meta = {"symbols": symbols}
    if source is not None:
        meta["trigger_source"] = source
    db.add(AnalysisResult(
        request_id=rid,
        timestamp=datetime.now(timezone.utc) - timedelta(minutes=minutes_ago),
        sentiment_data={}, signal={"signal_type": "HOLD"}, run_metadata=meta,
    ))
    db.commit()


def test_portfolio_filter_excludes_trade_list_runs():
    db = _db()
    _add(db, "legacy", 30, None, ["NVDA", "QQQ"])   # legacy rows without a source count as portfolio
    _add(db, "sched", 20, "auto_scheduler", ["NVDA", "QQQ"])
    _add(db, "tl-1", 5, "trade_list", ["TSN"])
    _add(db, "tl-2", 1, "trade_list", ["IESC"])
    ids = [r.request_id for r in portfolio_runs(db.query(AnalysisResult)).order_by(AnalysisResult.timestamp.desc())]
    assert ids == ["sched", "legacy"]
    assert {r.request_id for r in ticker_runs(db.query(AnalysisResult))} == {"tl-1", "tl-2"}


def test_hysteresis_previous_state_ignores_ticker_runs():
    db = _db()
    _add(db, "sched", 20, "auto_scheduler", ["NVDA", "QQQ"])
    _add(db, "tl-1", 1, "trade_list", ["TSN"])
    state = HysteresisService({}).latest_previous_analysis_state(db)
    assert state is not None and state["analysis"].request_id == "sched"


def test_retention_is_per_scope():
    db = _db()
    for i in range(3):
        _add(db, f"p{i}", 100 - i, "auto_scheduler", ["NVDA"])
    for i in range(10):
        _add(db, f"t{i}", 50 - i, "trade_list", [f"T{i}"])
    PersistenceService({}).prune_saved_analyses(db, keep_limit=3)
    db.commit()
    kept = {r.request_id for r in portfolio_runs(db.query(AnalysisResult))}
    assert kept == {"p0", "p1", "p2"}  # a Trade List batch can never evict portfolio runs
    assert len(list(ticker_runs(db.query(AnalysisResult)))) == 3
