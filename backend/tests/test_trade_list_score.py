"""Trade-list analyze ratings must stay per-symbol evidence composites.

Guard against the regression where _analyze_opportunity replaced the stored
composite (insider + external sources) with the LLM sentiment confidence,
which saturates at ~0.86 and flattens every card to the same number.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.append(str(Path(__file__).resolve().parents[1]))

from database.models import (
    Base, InsiderSignal, PriceHistory, ScrapedArticle, SecFiling, TradingOpportunity,
)
from routers.trade_list import _rebuild_composite_score, apply_analysis_gate


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine)
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


def _insider(db, symbol, value=300000):
    db.add(InsiderSignal(
        symbol=symbol,
        insider_name="John Doe",
        insider_title="CEO",
        value=value,
        qty=1000,
        price=300,
        unique_key=f"{symbol}|Doe|2026-01-01|1000|300",
    ))
    db.commit()


def _news(db, symbol, n=1):
    rows = []
    for i in range(n):
        content = f"{symbol} beats guidance, raises full-year forecast"
        rows.append(ScrapedArticle(
            source="rss",
            url=f"http://example.com/{symbol}/{i}",
            title=content,
            summary=content,
            full_content=content,
            discovered_at=datetime.now(timezone.utc),
        ))
    db.add_all(rows)
    db.commit()


def _filings(db, symbol, n=1):
    rows = []
    for i in range(n):
        rows.append(SecFiling(
            symbol=symbol,
            cik="1234567",
            accession_number=f"0001234567-26-00000{i}",
            form_type="8-K",
            filing_date=datetime.now(timezone.utc) - timedelta(days=i),
            primary_document_url=f"http://sec.gov/f/{symbol}/{i}",
        ))
    db.add_all(rows)
    db.commit()


def _volume_history(db, symbol, latest_ratio):
    """Seed 21 daily bars with `latest_ratio` = last volume / avg of prior 20."""
    rows = []
    for i in range(20):
        rows.append(PriceHistory(
            symbol=symbol,
            date=f"2026-01-{i+1:02d}",
            open=10, high=11, low=9, close=10, adj_close=10,
            volume=1_000_000,
        ))
    rows.append(PriceHistory(
        symbol=symbol,
        date="2026-01-21",
        open=10, high=11, low=9, close=10, adj_close=10,
        volume=int(1_000_000 * latest_ratio),
    ))
    db.add_all(rows)
    db.commit()


def test_ratings_differ_between_symbols(db):
    # Same catalyst, different external corroboration → different ratings.
    _insider(db, "AAA")
    _insider(db, "BBB")
    _news(db, "BBB", 3)

    a = _rebuild_composite_score(db, "AAA")
    b = _rebuild_composite_score(db, "BBB")
    assert a is not None and b is not None
    assert a != b


def test_catalyst_symbol_outranks_and_beats_social_cap(db):
    _insider(db, "CAT")
    _news(db, "CAT", 3)
    insider_plus_news = _rebuild_composite_score(db, "CAT")
    assert insider_plus_news is not None
    assert 50 < insider_plus_news <= 100  # catalyst unblocks the 50 cap


def test_news_only_symbol_honors_social_cap(db):
    _news(db, "SOC", 10)
    score = _rebuild_composite_score(db, "SOC")
    assert score is not None
    assert 0 < score <= 50


def test_volume_spike_unlocks_multi_source_catalyst_base(db):
    # Insider + news = 2 sources (base 55). Insider + news + volume spike =
    # 3 sources (base 65). The spike is real, cheap signal value from data
    # that was already persisted.
    _insider(db, "SPIK")
    _news(db, "SPIK", 1)
    _volume_history(db, "SPIK", latest_ratio=2.0)
    spike = _rebuild_composite_score(db, "SPIK")

    _insider(db, "SPOK")
    _news(db, "SPOK", 1)
    _volume_history(db, "SPOK", latest_ratio=1.0)
    flat = _rebuild_composite_score(db, "SPOK")

    assert spike is not None and flat is not None
    assert spike > flat
    assert spike - flat == 10  # 65 base vs 55 base; identical engagement/age penalties


def test_sec_filing_boosts_news_only_symbol(db):
    # News alone: 1 source (base 15). News + filing: 2 sources (base 30) —
    # filings corroborate even without an insider catalyst.
    _news(db, "FILED", 1)
    _filings(db, "FILED", 3)
    filed = _rebuild_composite_score(db, "FILED")

    _news(db, "NWK", 1)
    plain = _rebuild_composite_score(db, "NWK")

    assert filed is not None and plain is not None
    assert filed > plain
    assert filed <= 50  # still social-cap: filings are corroboration, not catalyst


def test_no_evidence_returns_none(db):
    # A symbol with no insider buys and no matching articles keeps its
    # existing score (caller falls back) instead of a fabricated number.
    assert _rebuild_composite_score(db, "ZZZ") is None

def _score_for(db, symbol, insider_value, news_count=1):
    """Single insider buy of `insider_value` plus `news_count` news articles."""
    _insider(db, symbol, value=insider_value)
    _news(db, symbol, news_count)
    return _rebuild_composite_score(db, symbol)


def test_insider_size_tiers_scale_score(db):
    # Same 2-source composition (insider + 1 news), only the purchase size
    # varies → the size tier must be the sole differentiator.
    tiny = _score_for(db, "NVW", 60_000)
    small = _score_for(db, "XYV", 150_000)
    mid = _score_for(db, "WZZ", 600_000)
    big = _score_for(db, "SPIK", 1_500_000)
    huge = _score_for(db, "SPOK", 6_000_000)

    assert tiny is not None and small is not None and mid is not None
    assert big is not None and huge is not None
    # Tiers: >100k → +2, >500k → +5, >1M → +7, >5M → +10, relative to <100k.
    assert small - tiny == 2
    assert mid - tiny == 5
    assert big - tiny == 7
    assert huge - tiny == 10
    # Scores stay capped at 100.
    assert huge <= 100


# ── Evidence age + analysis gate (#99: INBX / TSN scored 70 on HOLD) ────────

def _stale_news(db, symbol, n=3, days_old=30):
    when = datetime.now(timezone.utc) - timedelta(days=days_old)
    for i in range(n):
        content = f"{symbol} valuation debate and analyst recap"
        db.add(ScrapedArticle(
            source="rss", url=f"http://example.com/stale/{symbol}/{i}",
            title=content, summary=content, full_content=content,
            discovered_at=when, published_at=when,
        ))
    db.commit()


def test_stale_news_no_longer_unlocks_catalyst_base(db):
    # Insider + fresh news = 2 sources (base 55+). Same insider + only stale
    # news must not get the corroboration credit.
    _insider(db, "FRSH")
    _news(db, "FRSH", 3)
    fresh = _rebuild_composite_score(db, "FRSH")

    _insider(db, "OLDY")
    _stale_news(db, "OLDY", 3)
    stale = _rebuild_composite_score(db, "OLDY")

    assert fresh is not None and stale is not None
    assert stale < fresh


def test_all_stale_evidence_returns_all_stale_score(db):
    _stale_news(db, "DEAD", 6, days_old=60)
    assert _rebuild_composite_score(db, "DEAD") == 15  # trade_list_scoring.all_stale_score


def test_stale_insider_buy_is_not_a_catalyst(db):
    db.add(InsiderSignal(
        symbol="OLDI", insider_name="A B", insider_title="CEO", value=300000,
        qty=1000, price=300, trade_date="2020-01-01", filing_date="2020-01-03",
        unique_key="OLDI|AB|2020-01-01|1000|300",
    ))
    db.commit()
    _news(db, "OLDI", 3)
    score = _rebuild_composite_score(db, "OLDI")
    assert score is not None and score <= 50  # social-only cap: insider aged out


def test_gate_unrelated_low_confidence_tsn_case():
    gated, reasons = apply_analysis_gate(70, exposure_type="UNRELATED", signal_type="HOLD", confidence=0.05)
    assert gated <= 20
    assert gated == 10  # cap 20, then x0.5 for <35% confidence
    assert len(reasons) == 2


def test_gate_hold_neutral_inbx_case():
    gated, _ = apply_analysis_gate(70, exposure_type="DIRECT", signal_type="HOLD", confidence=0.6)
    assert gated == 40


def test_gate_leaves_actionable_signal_alone():
    gated, reasons = apply_analysis_gate(70, exposure_type="DIRECT", signal_type="LONG", confidence=0.8)
    assert gated == 70 and reasons == []


def test_gate_disabled_is_noop():
    cfg = {"analysis_gate": {"enabled": False}}
    gated, _ = apply_analysis_gate(70, exposure_type="UNRELATED", signal_type="HOLD", confidence=0.0, cfg=cfg)
    assert gated == 70


def test_gate_unknown_confidence_does_not_scale():
    gated, _ = apply_analysis_gate(60, exposure_type="DIRECT", signal_type="LONG", confidence=None)
    assert gated == 60
