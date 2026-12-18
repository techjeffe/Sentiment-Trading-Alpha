"""
Signal-replay backtesting engine.

(The module/class names are kept for import compatibility; the engine is
plain pandas/numpy and no longer depends on the vectorbt package.)

Execution model — point-in-time, no lookahead:

* A signal observed at bar ``t`` is executed at the **next** bar (``t+1``)
  at ``execution_prices`` (bar opens when supplied, else that bar's close).
* A position is held while the signal stays the same; it exits at the
  next-bar execution price after the signal changes (or is flattened at the
  last available price).
* Returns are compounded bar-by-bar with ``leverage`` applied to each bar
  (daily-reset leveraged-ETF behaviour, so 2x/3x instruments suffer volatility
  drag), and every entry/exit pays ``spread_bps/2 + slippage_bps``.
* Long profit is ``exit / entry - 1`` (the old engine inverted this).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd


@dataclass
class BacktestResult:
    """Results from a signal-replay backtest."""
    symbol: str
    total_return: float
    annualized_return: float
    sharpe_ratio: float
    max_drawdown: float
    win_rate: float
    total_trades: int
    winning_trades: int
    losing_trades: int
    avg_win_pct: float
    avg_loss_pct: float
    profit_factor: float
    lookback_days: int
    walk_forward_steps: int
    entry_prices: List[float] = field(default_factory=list)
    exit_prices: List[float] = field(default_factory=list)
    trade_dates: List[datetime] = field(default_factory=list)


def summarize(
    trade_returns_pct: List[float],
    bar_returns: pd.Series,
    *,
    risk_free_rate: float = 0.02,
) -> Dict[str, float]:
    """Summary metrics from per-trade net returns (%) and per-bar strategy returns (fraction)."""
    wins = [r for r in trade_returns_pct if r > 0]
    losses = [r for r in trade_returns_pct if r < 0]
    total_trades = len(trade_returns_pct)

    if len(bar_returns):
        equity = (1.0 + bar_returns.fillna(0.0)).cumprod()
        total_return = float(equity.iloc[-1] - 1.0) * 100.0
        running_max = equity.cummax()
        max_dd = float(((equity - running_max) / running_max).min()) * 100.0
        span_days = max(1, (bar_returns.index[-1] - bar_returns.index[0]).days or len(bar_returns))
        growth = max(1e-9, 1.0 + total_return / 100.0)
        annualized = (growth ** (365.0 / span_days) - 1.0) * 100.0
        std = float(bar_returns.std(ddof=0))
        excess = float(bar_returns.mean()) - risk_free_rate / 252.0
        sharpe = excess / std * np.sqrt(252.0) if std > 0 else 0.0
    else:
        total_return = annualized = max_dd = sharpe = 0.0

    gross_win = sum(wins)
    gross_loss = -sum(losses)
    if gross_loss > 0:
        profit_factor = gross_win / gross_loss
    else:
        profit_factor = float("inf") if gross_win > 0 else 0.0
    return {
        "total_return": total_return,
        "annualized_return": annualized,
        "sharpe_ratio": float(sharpe),
        "max_drawdown": max_dd,
        "win_rate": (len(wins) / total_trades * 100.0) if total_trades else 0.0,
        "total_trades": total_trades,
        "winning_trades": len(wins),
        "losing_trades": len(losses),
        "avg_win_pct": float(np.mean(wins)) if wins else 0.0,
        "avg_loss_pct": float(np.mean(losses)) if losses else 0.0,
        "profit_factor": profit_factor,
    }


class VectorBTBacktester:
    """Next-bar-execution signal replay with costs and leveraged daily-reset drag."""

    DEFAULT_LEVERAGE = 3.0
    DEFAULT_STOP_LOSS_PCT = 2.0
    DEFAULT_TAKE_PROFIT_PCT = 3.0
    DEFAULT_LOOKBACK_DAYS = 14
    DEFAULT_MIN_TRADES = 5
    DEFAULT_SPREAD_BPS = 2.0
    DEFAULT_SLIPPAGE_BPS = 2.0

    def __init__(
        self,
        leverage: float = DEFAULT_LEVERAGE,
        stop_loss_pct: float = DEFAULT_STOP_LOSS_PCT,
        take_profit_pct: float = DEFAULT_TAKE_PROFIT_PCT,
        lookback_days: int = DEFAULT_LOOKBACK_DAYS,
        spread_bps: float = DEFAULT_SPREAD_BPS,
        slippage_bps: float = DEFAULT_SLIPPAGE_BPS,
        daily_reset_drag: bool = True,
    ):
        self.leverage = float(leverage)
        self.stop_loss_pct = stop_loss_pct
        self.take_profit_pct = take_profit_pct
        self.lookback_days = lookback_days
        self.spread_bps = float(spread_bps)
        self.slippage_bps = float(slippage_bps)
        self.daily_reset_drag = bool(daily_reset_drag)

    @property
    def _cost_per_side(self) -> float:
        return (self.spread_bps / 2.0 + self.slippage_bps) / 10_000.0

    # ── core replay ──────────────────────────────────────────────────────
    def replay(
        self,
        prices: pd.Series,
        signals: pd.Series,
        execution_prices: Optional[pd.Series] = None,
    ) -> Tuple[List[Dict[str, Any]], pd.Series]:
        """Return (trades, per-bar strategy returns).

        ``prices`` are bar closes (mark-to-market); ``execution_prices`` are the
        fills (bar opens). ``signals`` use +1 long / -1 short / 0 flat and are
        aligned to ``prices``' index; the signal at bar t trades at bar t+1.
        """
        close = prices.astype(float)
        execp = (execution_prices if execution_prices is not None else prices).astype(float).reindex(close.index)
        execp = execp.fillna(close)
        sig = signals.reindex(close.index).fillna(0).astype(int).clip(-1, 1)
        n = len(close)
        bar_ret = pd.Series(0.0, index=close.index)
        trades: List[Dict[str, Any]] = []
        cost = self._cost_per_side

        def leg(a: float, b: float, direction: int) -> float:
            r = direction * (b / a - 1.0)
            return r * self.leverage if self.daily_reset_drag else r

        i = 0
        while i < n - 1:
            direction = int(sig.iloc[i])
            if direction == 0:
                i += 1
                continue
            # run of identical signals starting at i → entry at bar i+1
            j = i
            while j + 1 < n and int(sig.iloc[j + 1]) == direction:
                j += 1
            entry_idx = i + 1
            # The signal changes at bar j+1 (still held through that bar's
            # close); acting on it executes at bar j+2.
            exit_idx = j + 2 if j + 2 < n else None  # None → flatten at the last close
            entry_px = float(execp.iloc[entry_idx])

            equity = 1.0 - cost
            prev_px = entry_px
            last_hold = (exit_idx - 1) if exit_idx is not None else n - 1
            for k in range(entry_idx, last_hold + 1):
                r = leg(prev_px, float(close.iloc[k]), direction)
                equity *= 1.0 + r
                bar_ret.iloc[k] += r - (cost if k == entry_idx else 0.0)
                prev_px = float(close.iloc[k])
            if exit_idx is not None:
                exit_px = float(execp.iloc[exit_idx])
                r = leg(prev_px, exit_px, direction)
                equity *= 1.0 + r
                bar_ret.iloc[exit_idx] += r - cost
            else:
                exit_px = prev_px
                bar_ret.iloc[last_hold] -= cost
            equity *= 1.0 - cost
            trades.append(
                {
                    "direction": direction,
                    "entry_date": close.index[entry_idx],
                    "exit_date": close.index[exit_idx] if exit_idx is not None else close.index[-1],
                    "entry_price": entry_px,
                    "exit_price": exit_px,
                    "return_pct": (equity - 1.0) * 100.0,
                }
            )
            i = j + 1 if exit_idx is not None else n
        return trades, bar_ret

    def backtest(
        self,
        prices: pd.Series,
        signals: pd.Series,
        entry_prices: Optional[pd.Series] = None,
        exit_prices: Optional[pd.Series] = None,
        regime_filter: bool = False,
        execution_prices: Optional[pd.Series] = None,
    ) -> BacktestResult:
        """Replay ``signals`` over ``prices`` and summarise (see module docstring)."""
        if len(prices) < self.lookback_days + 1:
            raise ValueError(f"Insufficient data: need at least {self.lookback_days + 1} bars")

        if regime_filter:
            from services.regime import classify_regime_from_prices

            mask = pd.Series(
                [classify_regime_from_prices(prices.iloc[max(0, i - 30): i]) != "choppy" for i in range(len(prices))],
                index=prices.index,
            )
            signals = signals.mask(~mask, 0)

        trades, bar_ret = self.replay(prices, signals, execution_prices=execution_prices)
        m = summarize([t["return_pct"] for t in trades], bar_ret)
        return BacktestResult(
            symbol="",
            lookback_days=self.lookback_days,
            walk_forward_steps=0,
            entry_prices=[t["entry_price"] for t in trades][:20],
            exit_prices=[t["exit_price"] for t in trades][:20],
            trade_dates=[pd.Timestamp(t["entry_date"]).to_pydatetime() for t in trades][:20],
            **m,
        )

    def optimize_parameters(self, prices: pd.Series, signal_thresholds: List[float]) -> Dict[str, Any]:
        """Grid-search a momentum threshold (kept for API compatibility)."""
        best = {"threshold": signal_thresholds[0], "total_return": -float("inf"), "sharpe_ratio": -float("inf")}
        results = []
        rets = prices.pct_change().shift(1)  # signal uses information strictly before the bar
        for threshold in signal_thresholds:
            signals = (rets > threshold).astype(int)
            res = self.backtest(prices, signals)
            row = {
                "threshold": threshold,
                "total_return": res.total_return,
                "sharpe_ratio": res.sharpe_ratio,
                "max_drawdown": res.max_drawdown,
                "win_rate": res.win_rate,
            }
            results.append(row)
            if res.sharpe_ratio > best["sharpe_ratio"]:
                best = dict(row)
        return {"best_parameters": best, "all_results": results}
