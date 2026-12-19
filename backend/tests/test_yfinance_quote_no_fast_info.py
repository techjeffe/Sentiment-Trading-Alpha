"""get_realtime_quote must not touch deprecated Ticker.fast_info (#103)."""

from __future__ import annotations

import sys
import warnings
from pathlib import Path

import pandas as pd

sys.path.append(str(Path(__file__).resolve().parents[1]))

from services.data_ingestion import yfinance_client as yc


class FakeTicker:
    def __init__(self, symbol, daily):
        self._daily = daily

    @property
    def fast_info(self):
        warnings.warn("'Ticker.fast_info' is deprecated", DeprecationWarning)
        raise AssertionError("fast_info must not be used")

    def history(self, period=None, interval=None, **kw):
        if interval == "1d":
            return self._daily
        return pd.DataFrame()  # no extended-hours bars


def _daily(rows):
    idx = pd.date_range("2026-12-14", periods=len(rows), freq="D")
    return pd.DataFrame(rows, index=idx, columns=["Open", "High", "Low", "Close"])


def test_quote_uses_daily_history(monkeypatch):
    daily = _daily([[1, 11, 9, 10], [10, 13, 9.5, 12], [12, 14, 11, 13]])
    monkeypatch.setattr(yc.yf, "Ticker", lambda s: FakeTicker(s, daily))
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        q = yc.PriceClient().get_realtime_quote("SPY")
    assert q["current_price"] == 13.0
    assert q["previous_close"] == 12.0
    assert q["day_low"] == 11.0 and q["day_high"] == 14.0
    assert q["source"] == "yfinance_daily_history"


def test_single_bar_has_no_previous_close(monkeypatch):
    daily = _daily([[1, 11, 9, 10]])
    monkeypatch.setattr(yc.yf, "Ticker", lambda s: FakeTicker(s, daily))
    q = yc.PriceClient().get_realtime_quote("SPY")
    assert q["current_price"] == 10.0 and q["previous_close"] is None


def test_empty_history_does_not_raise(monkeypatch):
    monkeypatch.setattr(yc.yf, "Ticker", lambda s: FakeTicker(s, pd.DataFrame()))
    q = yc.PriceClient().get_realtime_quote("SPY")
    assert q is not None and q["current_price"] is None
