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

    def close_position_releasing_orders(self, symbol):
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


# ── Issue #89: shares held by open orders ────────────────────────────────────
import httpx

from services.alpaca_broker import AlpacaBroker


class _Resp:
    def __init__(self, status, text="", payload=None):
        self.status_code, self.text, self._p = status, text, payload
        self.request = httpx.Request("DELETE", "http://x")

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("err", request=self.request, response=self)

    def json(self):
        return self._p


def _broker(monkeypatch, delete_responses, open_orders):
    b = AlpacaBroker.__new__(AlpacaBroker)
    b._base, b._headers, b.mode = "http://x", {}, "live"
    deletes, cancelled = list(delete_responses), []
    monkeypatch.setattr(httpx, "delete", lambda url, **kw: deletes.pop(0))
    state = {"orders": list(open_orders)}
    b._get = lambda path: list(state["orders"])
    b.cancel_order = lambda oid: (cancelled.append(oid), state["orders"].clear())
    monkeypatch.setattr("time.sleep", lambda s: None)
    return b, cancelled


HELD = _Resp(403, '{"code":40310000,"held_for_orders":"0.01","message":"insufficient qty available"}')


def test_held_shares_cancel_orders_then_retry(monkeypatch):
    b, cancelled = _broker(monkeypatch, [HELD, _Resp(200, payload={"id": "c1", "side": "sell"})], [{"id": "stop1"}])
    result = b.close_position_releasing_orders("sgi")
    assert cancelled == ["stop1"] and result["released_order_ids"] == ["stop1"] and result["id"] == "c1"


def test_other_403_is_not_retried_and_cancels_nothing(monkeypatch):
    b, cancelled = _broker(monkeypatch, [_Resp(403, '{"message":"forbidden"}')], [{"id": "stop1"}])
    with pytest.raises(httpx.HTTPStatusError):
        b.close_position_releasing_orders("sgi")
    assert cancelled == []


def test_retry_failure_warns_position_may_be_unprotected(monkeypatch):
    b, cancelled = _broker(monkeypatch, [HELD, HELD], [{"id": "stop1"}])
    with pytest.raises(RuntimeError, match="unprotected"):
        b.close_position_releasing_orders("sgi")
    assert cancelled == ["stop1"]
