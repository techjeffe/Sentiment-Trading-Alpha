"""
Score → outcome validation service.

Shared by three callers so the report's shape is identical everywhere:
  - scripts/score_validation.py  (CLI / manual run)
  - routers/alpha.py             (GET /api/v1/alpha/score-validation)
  - main.py scheduler            (auto-run on interval)

Answers "if I see a score of 75, can I trust it's a buy?" with data instead
of belief. Every scored opportunity is measured against its forward return
(5 / 10 / 20 trading days after the score was assigned), bucketed by score,
and compared to a market benchmark so we measure ALPHA (excess return), not
just "did it go up".

The scores are a hypothesis until enough matured outcomes accumulate. The
report honestly reports immature counts; that IS the answer.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from database.models import TradingOpportunity, PriceHistory

BENCHMARK = "QQQ"
HORIZONS = (5, 10, 20)
BUCKETS = [(70, 101, ">= 70"), (50, 70, "50-69"), (30, 50, "30-49"), (0, 30, "< 30")]
VOLUME_THRESHOLD = 1.5  # house "ELEVATED" label, mirrors yfinance tech context


def _prices(db, symbol: str) -> List[PriceHistory]:
    rows = (
        db.query(PriceHistory)
        .filter(PriceHistory.symbol == symbol)
        .order_by(PriceHistory.date.asc())
        .all()
    )
    return [r for r in rows if r.close is not None and r.close > 0]


def _forward_returns(prices: List[PriceHistory], as_of_date: str) -> Dict[int, float]:
    """Return {horizon: pct return} for sorted daily bars, or {} if immature.
    Baseline = last close on/before the score date; each horizon = close `h`
    trading days later."""
    if not prices:
        return {}
    idx = None
    for i, r in enumerate(prices):
        if r.date[:10] <= as_of_date:
            idx = i
        else:
            break
    if idx is None:
        return {}
    base = prices[idx].close
    out: Dict[int, float] = {}
    for h in HORIZONS:
        fwd_idx = idx + h
        if fwd_idx >= len(prices):
            continue  # immature
        out[h] = (prices[fwd_idx].close / base - 1.0) * 100.0
    return out


def _mean(values: List[float]) -> Optional[float]:
    return round(sum(values) / len(values), 2) if values else None


def compute_report(db) -> Dict[str, Any]:
    """Compute the full validation report. Pure read — cheap enough to run on
    every page load; the auto-run scheduler keeps price history fresh so the
    forward windows keep maturing."""
    bm_prices = _prices(db, BENCHMARK)
    opps = db.query(TradingOpportunity).all()

    symbol_rows: List[Dict[str, Any]] = []
    for opp in opps:
        score = opp.score if opp.score is not None else 0
        as_of = opp.analyzed_at or opp.added_at
        if as_of is None:
            continue
        as_of_date = as_of.strftime("%Y-%m-%d") if hasattr(as_of, "strftime") else str(as_of)[:10]
        sym_prices = _prices(db, (opp.symbol or "").upper())
        fwd = _forward_returns(sym_prices, as_of_date)
        bm_fwd = _forward_returns(bm_prices, as_of_date)
        excess = {h: fwd[h] - bm_fwd[h] for h in fwd if h in bm_fwd}
        symbol_rows.append({
            "symbol": opp.symbol,
            "score": score,
            "as_of": as_of_date,
            "status": opp.status,
            "has_prices": bool(sym_prices),
            "fwd": {str(h): v for h, v in fwd.items()},
            "alpha": {str(h): v for h, v in excess.items()},
        })

    buckets: List[Dict[str, Any]] = []
    for lo, hi, label in BUCKETS:
        bucket = [r for r in symbol_rows if lo <= r["score"] < hi]
        matured = [r for r in bucket if r["fwd"]]
        row: Dict[str, Any] = {
            "label": label,
            "n": len(bucket),
            "matured": len(matured),
            "immature": len(bucket) - len(matured),
            "fwd": {},
            "alpha": {},
        }
        for h in HORIZONS:
            hv = str(h)
            row["fwd"][hv] = _mean([r["fwd"][hv] for r in matured if hv in r["fwd"]])
            row["alpha"][hv] = _mean([r["alpha"][hv] for r in matured if hv in r["alpha"]])
        buckets.append(row)

    matured_all = [r for r in symbol_rows if r["fwd"]]
    return {
        "as_of": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "benchmark": BENCHMARK,
        "total_opportunities": len(symbol_rows),
        "matured": len(matured_all),
        "immature": len(symbol_rows) - len(matured_all),
        "horizons": [str(h) for h in HORIZONS],
        "buckets": buckets,
        "symbols": symbol_rows,
        "hit_rate_5d": {
            "positive": sum(1 for r in matured_all if r["fwd"].get("5", 0) > 0),
            "n": len(matured_all),
        },
        "last_refresh": _last_refresh(db),
    }


def _last_refresh(db) -> Optional[str]:
    row = (
        db.query(PriceHistory)
        .order_by(PriceHistory.fetched_at.desc())
        .first()
    )
    if row and row.fetched_at:
        return row.fetched_at.strftime("%Y-%m-%d %H:%M")
    return None


def refresh_price_history(db, symbols: List[str]) -> Dict[str, Any]:
    """Pull ~14mo of history for new symbols and top up recent bars for the
    rest, so every scored opportunity has a measurable baseline and its forward
    windows keep maturing. Also refreshes the benchmark. Uses the existing PriceClient delta upsert (only missing dates).

    This is the action the auto-run scheduler performs so forward windows
    keep maturing without manual --fetch."""
    from services.data_ingestion.yfinance_client import PriceClient

    wanted = sorted({s.upper() for s in symbols if s} | {BENCHMARK})
    fetched: List[str] = []
    status: List[Dict[str, Any]] = []

    # Always pass every wanted symbol: the client only pulls missing dates
    # (delta) and skips symbols whose history is already fresh, so this is
    # cheap when nothing changed and keeps forward windows maturing.
    if wanted:
        client = PriceClient()
        results = client.pull_and_store_history(symbols=wanted, db=db, delay_seconds=3.0)
        _record_pull(results)
        fetched = [s for s, r in results.items() if r.get("rows")]
        status = [
            {"symbol": s, "status": r.get("status"), "rows": r.get("rows", 0), "error": r.get("error")}
            for s, r in sorted(results.items())
        ]

    return {
        "checked": wanted,
        "fetched": fetched,
        "still_missing": [s for s in wanted if not _prices(db, s)],
        "status": status,
    }


# Small in-memory record of the most recent pull, so the report endpoint can
# surface fetch status without re-pulling. Set by refresh_price_history.
_last_pull: Dict[str, Dict[str, Any]] = {}


def _record_pull(results: Dict[str, Dict[str, Any]]) -> None:
    global _last_pull
    _last_pull = results


def fetch_status() -> List[Dict[str, Any]]:
    global _last_pull
    return [
        {"symbol": s, "status": r.get("status"), "rows": r.get("rows", 0), "error": r.get("error")}
        for s, r in sorted(_last_pull.items())
    ]
