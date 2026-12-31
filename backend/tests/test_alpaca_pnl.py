"""Round-trip matching for Alpaca fills (issue #146)."""
import os
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine, text

from services.alpaca_broker import AlpacaBroker
from services.alpaca_pnl import match_round_trips


def fill(symbol, side, qty, price, day, order_id=None):
    return {"symbol": symbol, "side": side, "qty": qty, "price": price,
            "time": f"2026-09-{day:02d}T13:30:00Z", "order_id": order_id or f"{symbol}-{side}-{day}"}


def test_symbols_are_never_paired_with_each_other():
    trades = match_round_trips([fill("AAA", "buy", 1, 10, 1), fill("BBB", "sell", 1, 500, 2)])
    assert trades == []


def test_sell_is_not_matched_to_a_later_buy():
    trades = match_round_trips([fill("AAA", "sell", 1, 12, 1), fill("AAA", "buy", 1, 10, 2)])
    assert trades == []


def test_partial_fills_of_one_order_are_one_trade():
    trades = match_round_trips([
        fill("AAA", "buy", 1, 10, 1),
        fill("AAA", "buy", 1, 20, 2),
        fill("AAA", "sell", 1.5, 30, 3, "close"),
        fill("AAA", "sell", 0.5, 30, 3, "close"),
    ])
    assert len(trades) == 1
    assert trades[0]["qty"] == 2
    assert trades[0]["buy_price"] == 15
    assert trades[0]["pnl"] == 30


def test_short_round_trip():
    trades = match_round_trips([fill("AAA", "sell_short", 1, 20, 1), fill("AAA", "buy", 1, 15, 2)])
    assert [(t["sell_price"], t["buy_price"], t["pnl"]) for t in trades] == [(20, 15, 5)]


def test_get_all_fills_follows_pages():
    broker = AlpacaBroker("key", "secret")
    pages = [[{"id": str(i)} for i in range(100)], [{"id": "last"}]]
    with patch.object(broker, "_get", side_effect=pages) as get:
        assert len(broker.get_all_fills()) == 101
    assert get.call_args_list[1].args[0].endswith("page_token=99")


def test_migration_detaches_only_stale_links(tmp_path):
    from database import migrate as migrate_module

    engine = create_engine(f"sqlite:///{(tmp_path / 't.db').as_posix()}")
    from database.models import Base
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE alpaca_orders DROP COLUMN legacy_paper_trade_id")
        conn.execute(text(
            "INSERT INTO paper_trades (id, underlying, execution_ticker, signal_type, leverage,"
            " market_session, amount, shares, entry_price, entered_at)"
            " VALUES (1, 'AAA', 'AAA', 'LONG', '1x', 'open', 1, 1, 1, '2026-09-05 12:00:00')"
        ))
        for order_id, trade_id, created in [(1, 1, "2026-09-05 12:00:01"), (2, 1, "2026-08-01 12:00:00"),
                                            (3, 99, "2026-09-05 12:00:00")]:
            conn.execute(text(
                "INSERT INTO alpaca_orders (id, paper_trade_id, symbol, side, order_type, time_in_force,"
                " extended_hours, trading_mode, created_at, is_orphan, orphan_acknowledged)"
                " VALUES (:i, :t, 'AAA', 'buy', 'market', 'day', 0, 'live', :c, 0, 0)"
            ), {"i": order_id, "t": trade_id, "c": created})

    url = str(engine.url)
    with patch.object(migrate_module, "DATABASE_URL", url), \
         patch("database.engine.DECISION_LOG_PATH", tmp_path / "dl.db"):
        migrate_module.migrate()

    with engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT paper_trade_id, legacy_paper_trade_id FROM alpaca_orders ORDER BY id"
        )).fetchall()
    assert [tuple(r) for r in rows] == [(1, None), (None, 1), (None, 99)]
