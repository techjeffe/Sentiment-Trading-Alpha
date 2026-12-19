"""Manual live 'Close' must be logged so the Orders tab shows it (issue #78)."""
import asyncio

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database.models import AlpacaOrder, Base
from routers import alpaca as alpaca_router


class _Broker:
    mode = "live"

    def __init__(self, result=None, exc=None):
        self._result, self._exc = result, exc

    def close_position(self, symbol):
        if self._exc:
            raise self._exc
        return self._result


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[AlpacaOrder.__table__])
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def _close(db, broker, monkeypatch):
    monkeypatch.setattr(alpaca_router, "get_broker_from_keychain", lambda mode=None: broker)
    return asyncio.run(alpaca_router.close_alpaca_position("qqq", mode="live", _admin=None, db=db))


def test_accepted_close_is_recorded_and_pending(db, monkeypatch):
    resp = _close(db, _Broker({"id": "o1", "side": "sell", "qty": "0.5", "status": "accepted",
                               "type": "market", "submitted_at": "2026-12-18T15:00:00Z"}), monkeypatch)
    assert resp["ok"] and resp["pending"] is True
    row = db.query(AlpacaOrder).one()
    assert (row.symbol, row.side, row.status, row.trading_mode, row.qty) == ("QQQ", "sell", "accepted", "live", 0.5)


def test_failed_close_is_recorded_as_error(db, monkeypatch):
    with pytest.raises(HTTPException) as exc:
        _close(db, _Broker(exc=RuntimeError("403 insufficient qty")), monkeypatch)
    assert exc.value.status_code == 502
    row = db.query(AlpacaOrder).one()
    assert row.status == "error" and "insufficient qty" in row.error_message


def test_no_position_records_nothing(db, monkeypatch):
    resp = _close(db, _Broker({"message": "No open position", "already_closed": True}), monkeypatch)
    assert resp["pending"] is False
    assert db.query(AlpacaOrder).count() == 0
