"""
Rolling Information Coefficient service.

Computes the trailing Spearman IC between signal confidence and realized
forward return per symbol, plus a per-symbol 90th-percentile IC bar used by
the execution rules:

  - paper_trading sizes positions by `ic_score` (positive IC → larger size).
  - paper_trading's overnight de-risk exempts a 3x position only when the
    current trailing IC clears the symbol's own 90th-percentile bar
    (`ic_strong`), i.e. the edge is exceptional compared to recent history.

Reads the decision log (confidence) joined to trade_snapshots (realized
returns) — the same pairing the /api/alpha/ic endpoint reports.

All functions take sessions as arguments (caller-scoped, matching the
request-scoped convention in persistence_service) and never raise; a missing
decision log or empty history yields None so the caller can fall back.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import text, bindparam
from sqlalchemy.orm import Session

from config.logic_loader import LOGIC as _L
from services.regime import effective_rule

_DEFAULT_HORIZON = "1d"
_MAX_PAIRS = 400


def _spearman(xs: List[float], ys: List[float]) -> Optional[float]:
    def _rank(vals: List[float]) -> List[float]:
        order = sorted(range(len(vals)), key=lambda i: vals[i])
        ranks = [0.0] * len(vals)
        for idx, pos in enumerate(order):
            ranks[pos] = idx + 1
        return ranks

    if len(xs) < 5 or len(xs) != len(ys):
        return None
    try:
        rx, ry = _rank(xs), _rank(ys)
        n = len(xs)
        mean_rx = sum(rx) / n
        mean_ry = sum(ry) / n
        cov = sum((rx[i] - mean_rx) * (ry[i] - mean_ry) for i in range(n))
        var_x = sum((rx[i] - mean_rx) ** 2 for i in range(n))
        var_y = sum((ry[i] - mean_ry) ** 2 for i in range(n))
        if var_x == 0 or var_y == 0:
            return None
        return cov / ((var_x * var_y) ** 0.5)
    except Exception:
        return None


def _paired_series(
    dl_db: Session,
    main_db: Session,
    symbol: str,
    horizon: str,
    limit: int,
) -> List[Dict[str, Any]]:
    """(run_id, symbol, confidence, started_at) rows joined to 1h/1d/3d returns."""
    sym = str(symbol or "").upper().strip()
    if not sym or dl_db is None or main_db is None:
        return []

    dl_rows = dl_db.execute(
        text(
            """
            SELECT dls.symbol, dls.blended_confidence_score, dlr.run_id, dlr.started_at
            FROM decision_log_symbol dls
            JOIN decision_log_run dlr ON dlr.run_id = dls.run_id
            WHERE dls.symbol = :sym
              AND dls.blended_confidence_score IS NOT NULL
            ORDER BY dlr.started_at DESC
            LIMIT :lim
            """
        ),
        {"sym": sym, "lim": limit},
    ).fetchall()
    if not dl_rows:
        return []
    # DESC + LIMIT fetched the NEWEST rows; restore chronological (ascending)
    # order so trailing_ic / ic_percentile treat the tail as "most recent".
    dl_rows = list(reversed(dl_rows))
    run_ids = [r.run_id for r in dl_rows]
    ret_rows = main_db.execute(
        text(
            """
            SELECT t.request_id, t.underlying_symbol, ts.horizon_label, ts.raw_return_pct
            FROM trades t
            JOIN trade_snapshots ts ON ts.trade_id = t.id
            WHERE t.request_id IN :run_ids
              AND ts.horizon_label = :horizon
              AND ts.raw_return_pct IS NOT NULL
            """
        ).bindparams(bindparam("run_ids", expanding=True)),
        {"run_ids": run_ids, "horizon": horizon},
    ).fetchall()
    ret_by_run = {str(r.request_id): float(r.raw_return_pct) for r in ret_rows
                  if str(r.underlying_symbol or "").upper() == sym}

    pairs: List[Dict[str, Any]] = []
    for row in dl_rows:
        ret = ret_by_run.get(str(row.run_id))
        if ret is not None:
            pairs.append({"confidence": float(row.blended_confidence_score), "return": ret})
    return pairs


def trailing_ic(
    dl_db: Session,
    main_db: Session,
    symbol: str,
    horizon: str = _DEFAULT_HORIZON,
    window: int = 30,
) -> Optional[float]:
    """Spearman IC over the most recent `window` confidence/return pairs."""
    pairs = _paired_series(dl_db, main_db, symbol, horizon, _MAX_PAIRS)
    if len(pairs) < 5:
        return None
    recent = pairs[-window:]
    if len(recent) < 5:
        return None
    return _spearman([p["confidence"] for p in recent], [p["return"] for p in recent])


def ic_percentile(
    dl_db: Session,
    main_db: Session,
    symbol: str,
    pct: float = 90.0,
    horizon: str = _DEFAULT_HORIZON,
    window: int = 30,
    min_windows: int = 12,
) -> Optional[float]:
    """
    The `pct`-percentile of the trailing-IC series for this symbol.

    Computed over successive trailing windows of the recent history, so the
    bar is relative to this symbol's own recent edge distribution (a 3x
    overnight hold must clear the top decile of its own recent ICs).
    """
    pairs = _paired_series(dl_db, main_db, symbol, horizon, _MAX_PAIRS)
    if len(pairs) < min_windows + window:
        return None
    series: List[float] = []
    confs = [p["confidence"] for p in pairs]
    rets = [p["return"] for p in pairs]
    for i in range(len(pairs) - window):
        ic = _spearman(confs[i : i + window], rets[i : i + window])
        if ic is not None:
            series.append(ic)
    if len(series) < min_windows:
        return None
    series.sort(reverse=True)
    idx = max(0, min(len(series) - 1, int(round(len(series) * (100.0 - pct) / 100.0))))
    return series[idx]


def ic_quality(
    dl_db: Session,
    main_db: Session,
    symbol: str,
    window: int = 30,
    horizon: str = _DEFAULT_HORIZON,
) -> str:
    """
    "strong" if the current trailing IC clears the 90th-percentile bar,
    "weak" if the bar exists but the current IC misses it, "unknown" when
    there is not enough history to establish a bar (never exempts de-risking).
    """
    window = int(effective_rule("ic_scaling", "window_trades", window))
    horizon = str(effective_rule("ic_scaling", "horizon", horizon))
    pct = float(effective_rule("ic_scaling", "strong_pct", 90.0))
    try:
        current = trailing_ic(dl_db, main_db, symbol, horizon=horizon, window=window)
        bar = ic_percentile(dl_db, main_db, symbol, pct=pct, horizon=horizon, window=window)
    except Exception:
        return "unknown"
    if current is None or bar is None:
        return "unknown"
    return "strong" if current >= bar else "weak"


# ── Signed directional IC (issue #41 R5) ─────────────────────────────────────
#
# The legacy trailing_ic() correlates |confidence| with the realized return of
# *executed* trades, which cannot distinguish a predictive signal from a losing
# one (confidence is unsigned; HOLDs are excluded). The functions below
# correlate the SIGNED blended_directional_score with the underlying's forward
# return across every logged evaluation, HOLDs included.

_HORIZON_HOURS = {"1h": 1, "4h": 4, "1d": 24, "3d": 72}
_quarantined_symbols: Dict[str, bool] = {}


def _to_utc(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _daily_forward_return(bars: List[Any], started: datetime, days: int) -> Optional[float]:
    """% change from the close on/before the run date to the first close >= days later."""
    run_date = started.strftime("%Y-%m-%d")
    target_date = (started + timedelta(days=days)).strftime("%Y-%m-%d")
    entry = None
    for b in bars:
        if b.date <= run_date and b.close:
            entry = float(b.close)
    if not entry:
        return None
    for b in bars:
        if b.date >= target_date and b.date > run_date and b.close:
            return (float(b.close) / entry - 1.0) * 100.0
    return None


def _intraday_forward_return(symbol: str, started: datetime, hours: int) -> Optional[float]:
    try:
        import yfinance as yf

        df = yf.Ticker(symbol).history(
            start=(started - timedelta(days=2)).date(),
            end=(started + timedelta(days=3)).date(),
            interval="1h",
        )
        if df is None or df.empty:
            return None
        idx = df.index
        if getattr(idx, "tz", None) is None:
            idx = idx.tz_localize(timezone.utc)
        closes = df["Close"].astype(float)
        before = closes[idx <= started]
        after = closes[idx >= started + timedelta(hours=hours)]
        if before.empty or after.empty or float(before.iloc[-1]) <= 0:
            return None
        return (float(after.iloc[0]) / float(before.iloc[-1]) - 1.0) * 100.0
    except Exception:
        return None


def _signed_pairs(
    dl_db: Session,
    main_db: Session,
    symbol: str,
    horizon: str,
    event_type: Optional[str],
    limit: int,
) -> List[Dict[str, Any]]:
    sym = str(symbol or "").upper().strip()
    if not sym or dl_db is None or main_db is None:
        return []
    sql = """
        SELECT dls.blended_directional_score AS score, dlr.started_at AS started_at
        FROM decision_log_symbol dls
        JOIN decision_log_run dlr ON dlr.run_id = dls.run_id
        WHERE dls.symbol = :sym
          AND dls.blended_directional_score IS NOT NULL
    """
    params: Dict[str, Any] = {"sym": sym, "lim": limit}
    if event_type:
        sql += " AND dls.event_type = :ev"
        params["ev"] = event_type
    sql += " ORDER BY dlr.started_at DESC LIMIT :lim"
    rows = list(reversed(dl_db.execute(text(sql), params).fetchall()))  # chronological
    if not rows:
        return []

    hours = _HORIZON_HOURS.get(horizon, 24)
    bars: List[Any] = []
    if hours >= 24:
        from database.models import PriceHistory

        bars = (
            main_db.query(PriceHistory)
            .filter(PriceHistory.symbol == sym)
            .order_by(PriceHistory.date.asc())
            .all()
        )
    pairs: List[Dict[str, Any]] = []
    for r in rows:
        started = _to_utc(r.started_at)
        if started is None:
            continue
        ret = (
            _daily_forward_return(bars, started, max(1, hours // 24))
            if hours >= 24
            else _intraday_forward_return(sym, started, hours)
        )
        if ret is None:
            continue
        pairs.append({"score": float(r.score), "return": float(ret)})
    return pairs


def _profit_factor(pairs: List[Dict[str, Any]], min_abs: float) -> Optional[float]:
    """Gross wins / gross losses of the direction implied by each signal (HOLD band excluded)."""
    wins = losses = 0.0
    for p in pairs:
        if abs(p["score"]) < min_abs:
            continue
        pnl = p["return"] if p["score"] > 0 else -p["return"]
        if pnl > 0:
            wins += pnl
        else:
            losses += -pnl
    if wins == 0.0 and losses == 0.0:
        return None
    if losses == 0.0:
        return float("inf")
    return wins / losses


def compute_rolling_ic(
    dl_db: Session,
    main_db: Session,
    symbol: str,
    horizon: str = _DEFAULT_HORIZON,
    event_type: Optional[str] = None,
    window: Optional[int] = None,
) -> Dict[str, Any]:
    """Signed directional IC: Spearman(blended_directional_score, forward return).

    Uses every logged evaluation for the symbol (HOLDs and untraded runs
    included), optionally segmented by ``event_type``. Never raises.
    """
    out: Dict[str, Any] = {
        "symbol": str(symbol or "").upper(),
        "horizon": horizon,
        "event_type": event_type,
        "ic_score": None,
        "sample_count": 0,
        "profit_factor": None,
    }
    try:
        qcfg = _L.get("quarantine") or {}
        win = int(window or qcfg.get("window", 60))
        pairs = _signed_pairs(dl_db, main_db, symbol, horizon, event_type, _MAX_PAIRS)[-win:]
        out["sample_count"] = len(pairs)
        if pairs:
            out["ic_score"] = _spearman([p["score"] for p in pairs], [p["return"] for p in pairs])
            out["profit_factor"] = _profit_factor(pairs, float(qcfg.get("min_signal_abs", 0.10)))
    except Exception as exc:
        print(f"[rolling_ic] compute_rolling_ic failed for {symbol}: {exc}")
    return out


def evaluate_quarantine(symbol: str, stats: Dict[str, Any]) -> Dict[str, Any]:
    """Apply the negative-edge rule (with recovery hysteresis) to compute_rolling_ic() stats."""
    cfg = _L.get("quarantine") or {}
    sym = str(symbol or "").upper()
    result = {"quarantined": False, "quarantine_reason": ""}
    if not cfg.get("enabled", True):
        return result
    n = int(stats.get("sample_count") or 0)
    ic = stats.get("ic_score")
    pf = stats.get("profit_factor")
    if n < int(cfg.get("min_samples", 20)):
        _quarantined_symbols.pop(sym, None)
        return result

    min_ic = float(cfg.get("min_ic", 0.0))
    recover_ic = float(cfg.get("recover_ic", 0.03))
    min_pf = float(cfg.get("min_profit_factor", 0.85))
    reason = ""
    if ic is not None and ic <= min_ic:
        reason = f"negative_ic (IC={ic:+.3f} <= {min_ic:+.2f}, n={n})"
    elif pf is not None and pf < min_pf:
        reason = f"low_profit_factor (PF={pf:.2f} < {min_pf:.2f}, n={n})"
    elif _quarantined_symbols.get(sym) and (ic is None or ic <= recover_ic):
        reason = f"awaiting_recovery (IC={ic if ic is None else round(ic, 3)} <= +{recover_ic:.2f})"

    if reason:
        _quarantined_symbols[sym] = True
        result.update(quarantined=True, quarantine_reason=reason)
    else:
        _quarantined_symbols.pop(sym, None)
    return result


def fetch_sizing_ic(
    dl_db: Session,
    main_db: Session,
    symbol: str,
) -> Dict[str, Any]:
    """
    One-call package for persistence_service.

    Returns ic_score / ic_strong (sizing, de-risk exemption) plus the
    negative-edge quarantine verdict: quarantined, quarantine_reason,
    sample_count, profit_factor. ``ic_score`` is the signed directional IC when
    enough resolved observations exist, else the legacy confidence IC.

    Never raises; every key defaults to a neutral value so sizing and the
    de-risk exemption degrade gracefully when the decision log is empty.
    """
    neutral: Dict[str, Any] = {
        "ic_score": None,
        "ic_strong": False,
        "quarantined": False,
        "quarantine_reason": "",
        "sample_count": 0,
        "profit_factor": None,
    }
    window = int(effective_rule("ic_scaling", "window_trades", 30))
    horizon = str(effective_rule("ic_scaling", "horizon", _DEFAULT_HORIZON))
    try:
        legacy_ic = trailing_ic(dl_db, main_db, symbol, horizon=horizon, window=window)
        quality = ic_quality(dl_db, main_db, symbol, window=window, horizon=horizon)
    except Exception:
        return neutral

    pkg = dict(neutral, ic_score=legacy_ic, ic_strong=quality == "strong")
    try:
        qhorizon = str((_L.get("quarantine") or {}).get("horizon", _DEFAULT_HORIZON))
        stats = compute_rolling_ic(dl_db, main_db, symbol, horizon=qhorizon)
        pkg["sample_count"] = stats["sample_count"]
        pkg["profit_factor"] = stats["profit_factor"]
        if stats["ic_score"] is not None:
            pkg["ic_score"] = stats["ic_score"]
        pkg.update(evaluate_quarantine(symbol, stats))
    except Exception as exc:
        print(f"[rolling_ic] quarantine evaluation failed for {symbol}: {exc}")
    return pkg
