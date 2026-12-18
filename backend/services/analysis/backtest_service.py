"""
BacktestService — point-in-time replay of logged signals.

Replays the system's own decisions from ``decision_log_symbol`` against daily
prices: a decision made on day *t* is executed at the **next bar's open**, held
until the logged signal changes, and charged spread + slippage (plus
leveraged-ETF daily-reset drag when the replayed instrument is leveraged).

This replaces the previous momentum walk-forward, which ignored sentiment
entirely, fabricated ``annualized_return`` / ``win_rate`` and entered on the
same close that produced the return.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import pandas as pd
from sqlalchemy import text
from sqlalchemy.orm import Session

from services.backtesting.vectorbt_engine import VectorBTBacktester, summarize

_LONG_THRESHOLD = 0.30  # fallback when a log row has no final_signal_type
_PF_CAP = 999.0         # JSON/pydantic-safe stand-in for an infinite profit factor


def _empty(lookback_days: int, **extra: Any) -> Dict[str, Any]:
    return {
        "total_return": 0.0,
        "annualized_return": 0.0,
        "sharpe_ratio": 0.0,
        "max_drawdown": 0.0,
        "win_rate": 0.0,
        "total_trades": 0,
        "winning_trades": 0,
        "losing_trades": 0,
        "avg_win_pct": 0.0,
        "avg_loss_pct": 0.0,
        "profit_factor": 0.0,
        "lookback_days": lookback_days,
        "walk_forward_steps": 0,
        **extra,
    }


class BacktestService:
    """Replays logged signals; never fabricates metrics."""

    def __init__(self, logic_config: dict[str, Any]) -> None:
        self._L = logic_config

    async def run_backtest(
        self,
        symbols: List[str],
        sentiment_results: Dict[str, Dict],
        lookback_days: int = 14,
        risk_profile: str = "standard",
        db: Optional[Session] = None,
        dl_db: Optional[Session] = None,
        leverage: float = 1.0,
    ) -> Dict[str, Any]:
        """Replay decision-log signals for ``symbols`` over the last ``lookback_days``.

        ``sentiment_results`` is accepted for call-site compatibility; the replay
        uses only decisions already logged (point-in-time), never the current run.
        """
        if db is None or dl_db is None or not symbols:
            return _empty(lookback_days)

        engine = VectorBTBacktester(leverage=leverage, lookback_days=1)
        all_trades: List[Dict[str, Any]] = []
        bar_series: List[pd.Series] = []
        covered: List[str] = []

        for symbol in {str(s).upper() for s in symbols}:
            prices, opens, signals = self._load_series(db, dl_db, symbol, lookback_days)
            if prices is None or len(prices) < 2 or not signals.any():
                continue
            trades, bar_ret = engine.replay(prices, signals, execution_prices=opens)
            for t in trades:
                t["symbol"] = symbol
            all_trades.extend(trades)
            bar_series.append(bar_ret)
            covered.append(symbol)

        if not bar_series:
            return _empty(lookback_days)

        # Equal-weight portfolio of the replayed symbols.
        portfolio = pd.concat(bar_series, axis=1).fillna(0.0).mean(axis=1).sort_index()
        m = summarize([t["return_pct"] for t in all_trades], portfolio)
        pf = m["profit_factor"]
        target = 1.0 if str(risk_profile or "").lower().strip() in {"moderate", "aggressive", "standard", "custom"} else 0.0
        return {
            "total_return": m["total_return"],
            "annualized_return": m["annualized_return"],
            "sharpe_ratio": m["sharpe_ratio"],
            "max_drawdown": m["max_drawdown"],
            "win_rate": m["win_rate"],
            "total_trades": m["total_trades"],
            "winning_trades": m["winning_trades"],
            "losing_trades": m["losing_trades"],
            "avg_win_pct": m["avg_win_pct"],
            "avg_loss_pct": m["avg_loss_pct"],
            "profit_factor": _PF_CAP if pf == float("inf") else pf,
            "lookback_days": lookback_days,
            "walk_forward_steps": 0,
            "regime_validation": {
                "method": "point_in_time_signal_replay",
                "symbols": sorted(covered),
                "standard_acceptance": {
                    "target_sharpe": target,
                    "passed_sharpe": m["sharpe_ratio"] >= target if target > 0 else True,
                    "passed": (m["sharpe_ratio"] >= target) if target > 0 else True,
                },
            },
        }

    # ── data loading ─────────────────────────────────────────────────────
    @staticmethod
    def _load_series(db: Session, dl_db: Session, symbol: str, lookback_days: int):
        from database.models import PriceHistory

        rows = dl_db.execute(
            text(
                """
                SELECT dls.blended_directional_score AS score,
                       dls.final_signal_type        AS sig,
                       dlr.started_at               AS started_at
                FROM decision_log_symbol dls
                JOIN decision_log_run dlr ON dlr.run_id = dls.run_id
                WHERE dls.symbol = :sym
                ORDER BY dlr.started_at ASC
                """
            ),
            {"sym": symbol},
        ).fetchall()
        if not rows:
            return None, None, pd.Series(dtype=int)

        decisions: Dict[str, int] = {}
        for r in rows:  # last decision of each day wins
            ts = pd.Timestamp(r.started_at)
            day = ts.strftime("%Y-%m-%d")
            sig = str(r.sig or "").upper()
            if sig == "LONG":
                val = 1
            elif sig == "SHORT":
                val = -1
            elif sig == "HOLD":
                val = 0
            else:
                score = float(r.score or 0.0)
                val = 1 if score >= _LONG_THRESHOLD else (-1 if score <= -_LONG_THRESHOLD else 0)
            decisions[day] = val

        # Anchor the window on the newest logged decision (not wall-clock) so a
        # stale log is replayed as-is rather than silently emptied.
        last_day = pd.Timestamp(max(decisions))
        first_day = last_day - pd.Timedelta(days=int(lookback_days))
        bars = (
            db.query(PriceHistory)
            .filter(PriceHistory.symbol == symbol, PriceHistory.date >= first_day.strftime("%Y-%m-%d"))
            .order_by(PriceHistory.date.asc())
            .all()
        )
        bars = [b for b in bars if b.close and b.open]
        if len(bars) < 2:
            return None, None, pd.Series(dtype=int)

        idx = pd.DatetimeIndex([pd.Timestamp(b.date) for b in bars])
        prices = pd.Series([float(b.close) for b in bars], index=idx)
        opens = pd.Series([float(b.open) for b in bars], index=idx)
        sig_series = pd.Series(
            [decisions.get(d.strftime("%Y-%m-%d")) for d in idx], index=idx, dtype="float"
        )
        # A day without a logged decision keeps the previous stance (positions persist).
        signals = sig_series.ffill().fillna(0).astype(int)
        # Drop the replay's trailing day that has no decision yet (signal only known up to last_day).
        signals[idx > last_day] = 0
        return prices, opens, signals
