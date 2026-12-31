"""
Round-trip matching for Alpaca fills.

One matcher shared by every realized-P&L reader. Fills are matched FIFO per
symbol, in time order, so a closing fill can only match an earlier opening fill.
alpaca_orders.paper_trade_id is deliberately not used: it is not a safe key for
pairing (a paper-trading reset lets SQLite reuse ids).
"""

from collections import deque
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List

_QTY_EPSILON = 1e-10


def _as_utc(value: Any) -> datetime:
    """Parse an Alpaca ISO string or a (naive UTC) database datetime."""
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def match_round_trips(fills: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Turn fills into closed trades, newest first.

    Each fill: symbol, side ("buy" | "sell" | "sell_short"), qty, price, time,
    order_id. "sell" only closes longs and "buy" covers shorts before opening a
    long. A closing quantity with no earlier opening fill is skipped, since its
    cost is unknown. All fills of one closing order become one closed trade.
    Stock splits are not adjusted for.
    """
    longs: Dict[str, deque] = {}
    shorts: Dict[str, deque] = {}
    closed: Dict[Any, Dict[str, Any]] = {}

    def close(lots, fill, remaining, is_short):
        while lots and remaining > _QTY_EPSILON:
            lot = lots[0]
            qty = min(lot[0], remaining)
            buy_price, sell_price = (fill["price"], lot[1]) if is_short else (lot[1], fill["price"])
            trip = closed.setdefault(
                (fill["symbol"], fill["order_id"]),
                {"symbol": fill["symbol"], "order_id": fill["order_id"], "qty": 0.0, "cost": 0.0, "proceeds": 0.0},
            )
            trip["qty"] += qty
            trip["cost"] += buy_price * qty
            trip["proceeds"] += sell_price * qty
            trip["closed_at"] = fill["time"]
            lot[0] -= qty
            remaining -= qty
            if lot[0] <= _QTY_EPSILON:
                lots.popleft()
        return remaining

    for fill in sorted(fills, key=lambda f: _as_utc(f["time"])):
        symbol, side, qty = fill["symbol"], fill["side"], fill["qty"]
        if qty <= 0 or fill["price"] <= 0:
            continue
        if side == "buy":
            remaining = close(shorts.get(symbol), fill, qty, is_short=True)
            if remaining > _QTY_EPSILON:
                longs.setdefault(symbol, deque()).append([remaining, fill["price"]])
        elif side == "sell":
            close(longs.get(symbol), fill, qty, is_short=False)
        elif side == "sell_short":
            shorts.setdefault(symbol, deque()).append([qty, fill["price"]])

    trades = [
        {
            "symbol": t["symbol"],
            "order_id": t["order_id"],
            "buy_price": t["cost"] / t["qty"],
            "sell_price": t["proceeds"] / t["qty"],
            "qty": t["qty"],
            "pnl": t["proceeds"] - t["cost"],
            "closed_at": t["closed_at"],
        }
        for t in closed.values()
    ]
    trades.sort(key=lambda t: _as_utc(t["closed_at"]), reverse=True)
    return trades


def fills_from_activities(activities: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Normalise Alpaca FILL activities."""
    fills = []
    for act in activities:
        symbol = str(act.get("symbol") or "").upper().strip()
        time = act.get("transaction_time")
        if not symbol or not time:
            continue
        fills.append({
            "symbol": symbol,
            "side": str(act.get("side") or "").lower().strip(),
            "qty": float(act.get("qty") or 0),
            "price": float(act.get("price") or 0),
            "time": time,
            "order_id": act.get("order_id") or act.get("id"),
        })
    return fills


def fills_from_db(db, trading_mode: str = "live") -> List[Dict[str, Any]]:
    """Normalise filled alpaca_orders rows."""
    from database.models import AlpacaOrder

    orders = (
        db.query(AlpacaOrder)
        .filter(
            AlpacaOrder.trading_mode == trading_mode,
            AlpacaOrder.status == "filled",
            AlpacaOrder.filled_avg_price.isnot(None),
            AlpacaOrder.filled_qty.isnot(None),
            AlpacaOrder.filled_at.isnot(None),
        )
        .all()
    )
    fills = []
    for order in orders:
        raw = order.raw_response if isinstance(order.raw_response, dict) else {}
        side = str(order.side or "").lower()
        if side == "sell" and raw.get("position_intent") == "sell_to_open":
            side = "sell_short"
        fills.append({
            "symbol": str(order.symbol or "").upper(),
            "side": side,
            "qty": float(order.filled_qty),
            "price": float(order.filled_avg_price),
            "time": order.filled_at,
            "order_id": order.id,
        })
    return fills
