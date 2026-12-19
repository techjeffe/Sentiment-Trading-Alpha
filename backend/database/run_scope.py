"""Scope helpers for persisted analysis runs.

A *portfolio* run analyzes the tracked-symbol set (dashboard, auto-scheduler,
snapshot re-runs).  A *ticker-scoped* run analyzes one symbol on demand (Trade
List "Re-analyze" / "Analyze All").  Both are stored as ``AnalysisResult`` rows,
so every consumer that wants "the latest portfolio run" (dashboard readout,
hysteresis / previous signal, remote snapshots, run-duration estimates,
retention) must filter ticker-scoped rows out.  ``trigger_source`` is persisted
in ``run_metadata`` to tell them apart.
"""
from __future__ import annotations

from sqlalchemy import func, or_

from database.models import AnalysisResult

# trigger_source values that analyze a single opportunity rather than the portfolio.
TICKER_SCOPED_SOURCES = ("trade_list",)


def _source_expr():
    return func.json_extract(AnalysisResult.run_metadata, "$.trigger_source")


def portfolio_runs(query):
    """Restrict an AnalysisResult query to portfolio-scope runs (legacy rows with no source count as portfolio)."""
    src = _source_expr()
    return query.filter(or_(src.is_(None), src.notin_(TICKER_SCOPED_SOURCES)))


def ticker_runs(query):
    """Restrict an AnalysisResult query to ticker-scoped runs."""
    return query.filter(_source_expr().in_(TICKER_SCOPED_SOURCES))


def is_ticker_scoped(run_metadata) -> bool:
    return str((run_metadata or {}).get("trigger_source") or "") in TICKER_SCOPED_SOURCES
