"""Old unresolved snapshots must fall back to daily bars, not 15m (Yahoo 60-day limit)."""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

sys.path.append(str(Path(__file__).resolve().parents[1]))

from services.pnl_tracker import PnLTracker


class _FakeClient:
    def __init__(self):
        self.calls = []

    def get_ohlcv_data_range(self, symbol, start, end, interval):
        self.calls.append(interval)
        if interval == "15m":
            return None  # what yfinance effectively does beyond 60 days
        idx = pd.DatetimeIndex(
            [datetime(2026, 9, 8, 4, tzinfo=timezone.utc), datetime(2026, 9, 9, 4, tzinfo=timezone.utc)]
        )
        return pd.DataFrame({"Close": [100.0, 101.0]}, index=idx)


def _tracker(client):
    t = PnLTracker.__new__(PnLTracker)
    t.price_client = client
    return t


def test_old_target_uses_daily_bar():
    client = _FakeClient()
    now = datetime(2026, 12, 18, tzinfo=timezone.utc)
    target = datetime(2026, 9, 9, 15, tzinfo=timezone.utc)
    res = _tracker(client)._resolve_price_at_or_after("NOW", target, now)
    assert client.calls == ["1d"]
    assert res["price"] == 101.0 and res["source_interval"] == "1d"


def test_recent_target_still_uses_15m():
    client = _FakeClient()
    now = datetime(2026, 12, 18, 18, tzinfo=timezone.utc)
    target = now - timedelta(days=2)
    _tracker(client)._resolve_price_at_or_after("NOW", target, now)
    assert client.calls == ["15m"]
