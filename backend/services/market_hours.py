"""Single source of truth for the US equity session schedule (Alpaca 23/5).

Alpaca's week runs Sunday 8 PM ET -> Friday 8 PM ET (overnight session joined by
the NMS exchanges on Dec 6 2026). Sessions, all ET:
  overnight   20:00 -> 04:00   (limit orders only; Sun 20:00 starts the week,
                                Fri 20:00 ends it)
  pre-market  04:00 -> 09:30
  open        09:30 -> 16:00
  after-hours 16:00 -> 20:00
  closed      Fri 20:00 -> Sun 20:00

Not modelled: market holidays (Alpaca has no overnight session the evening before
a full holiday). Orders sent then are queued by the broker.
"""
from datetime import datetime, time as time_cls
from zoneinfo import ZoneInfo

MARKET_TZ = ZoneInfo("America/New_York")

OVERNIGHT_OPEN = time_cls(20, 0)
OVERNIGHT_CLOSE = time_cls(4, 0)
REGULAR_OPEN = time_cls(9, 30)
REGULAR_CLOSE = time_cls(16, 0)

EXTENDED_STATUSES = frozenset({"pre-market", "after-hours", "overnight"})


def classify(now_et: datetime | None = None) -> str:
    """Return 'overnight' | 'pre-market' | 'open' | 'after-hours' | 'closed'."""
    now_et = now_et or datetime.now(MARKET_TZ)
    wd, t = now_et.weekday(), now_et.time()  # Mon=0 ... Sun=6
    if wd == 5:
        return "closed"
    if wd == 6:
        return "overnight" if t >= OVERNIGHT_OPEN else "closed"
    if t >= OVERNIGHT_OPEN:
        return "closed" if wd == 4 else "overnight"   # Friday 8 PM ends the week
    if t < OVERNIGHT_CLOSE:
        return "overnight"
    if t < REGULAR_OPEN:
        return "pre-market"
    if t <= REGULAR_CLOSE:
        return "open"
    return "after-hours"


def is_tradeable(status: str, allow_extended_hours: bool) -> bool:
    return status == "open" or (bool(allow_extended_hours) and status in EXTENDED_STATUSES)
