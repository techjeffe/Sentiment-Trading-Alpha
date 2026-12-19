"""Session schedule (Alpaca 23/5) and the extended-hours toggle (issue #93)."""
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from services import market_hours as mh
from services import paper_trading as pt

ET = ZoneInfo("America/New_York")


def at(y, m, d, h, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=ET)


@pytest.mark.parametrize("when,status", [
    (at(2026, 12, 16, 2), "overnight"),      # Wed 2 AM
    (at(2026, 12, 16, 6), "pre-market"),
    (at(2026, 12, 16, 10), "open"),
    (at(2026, 12, 16, 17), "after-hours"),
    (at(2026, 12, 16, 21), "overnight"),     # Wed 9 PM, exchanges + ATS
    (at(2026, 12, 14, 1), "overnight"),      # Mon 1 AM: Sunday-evening session
    (at(2026, 12, 18, 3), "overnight"),      # Fri 3 AM
    (at(2026, 12, 18, 21), "closed"),        # Fri 9 PM: week is over
    (at(2026, 12, 19, 12), "closed"),        # Sat
    (at(2026, 12, 20, 12), "closed"),        # Sun midday
    (at(2026, 12, 20, 21), "overnight"),     # Sun 9 PM: week starts
])
def test_classify(when, status):
    assert mh.classify(when) == status


@pytest.mark.parametrize("status,allow,expected", [
    ("open", False, True), ("open", True, True),
    ("pre-market", False, False), ("after-hours", False, False), ("overnight", False, False),
    ("pre-market", True, True), ("after-hours", True, True), ("overnight", True, True),
    ("closed", True, False),
])
def test_tradeable_respects_toggle(status, allow, expected):
    assert mh.is_tradeable(status, allow) is expected


def test_market_status_and_broker_agree(monkeypatch):
    from services import alpaca_broker as ab

    class Cfg:
        allow_extended_hours_trading = True

    monkeypatch.setattr(mh, "classify", lambda now_et=None: "overnight")
    assert pt.market_status(True)["tradeable"] is True
    assert ab._is_extended_hours_now(Cfg()) is True
    Cfg.allow_extended_hours_trading = False
    assert pt.market_status(False)["tradeable"] is False
    assert ab._is_extended_hours_now(Cfg()) is False
