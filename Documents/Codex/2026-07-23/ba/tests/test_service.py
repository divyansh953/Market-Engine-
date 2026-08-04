from decimal import Decimal

import pytest

from market_engine.db import Database
from market_engine.domain import DomainError, NewOrder, OrderType, Side
from market_engine.service import MarketService


@pytest.fixture()
def market():
    service = MarketService(Database())
    service.bootstrap_user("seller", Decimal("0"), {"p1": 100})
    service.bootstrap_user("buyer", Decimal("1000"), {})
    return service


def order(request_id, user, side, kind, qty, price=None):
    return NewOrder(request_id, user, "p1", side, kind, qty, Decimal(price) if price else None)


def test_price_time_priority_and_atomic_settlement(market):
    first = market.submit(order("sell-1", "seller", Side.SELL, OrderType.LIMIT, 10, "10"))
    second = market.submit(order("sell-2", "seller", Side.SELL, OrderType.LIMIT, 10, "10"))
    buy = market.submit(order("buy-1", "buyer", Side.BUY, OrderType.LIMIT, 15, "11"))
    statuses = {row["order_id"]: row["status"] for row in market.db.conn.execute("SELECT order_id, status FROM orders")}
    assert statuses[first["order_id"]] == "FILLED"
    assert statuses[second["order_id"]] == "PARTIALLY_FILLED"
    assert buy["status"] == "FILLED"
    assert market.snapshot("buyer", "p1") == {"wallet": {"available": "850.0", "reserved": "0.0"}, "position": {"available": 15, "reserved": 0}}
    assert market.db.conn.execute("SELECT count(*) FROM trades").fetchone()[0] == 2
    assert market.db.conn.execute("SELECT count(*) FROM ledger_entries").fetchone()[0] == 8


def test_partial_fill_leaves_reserved_limit_order(market):
    market.submit(order("sell", "seller", Side.SELL, OrderType.LIMIT, 40, "10"))
    result = market.submit(order("buy", "buyer", Side.BUY, OrderType.LIMIT, 100, "10"))
    assert result["status"] == "PARTIALLY_FILLED"
    assert result["remaining_qty"] == 60
    assert market.snapshot("buyer", "p1")["wallet"] == {"available": "0.0", "reserved": "600.0"}


def test_idempotency_prevents_double_execution(market):
    market.submit(order("sell", "seller", Side.SELL, OrderType.LIMIT, 10, "10"))
    original = market.submit(order("retry-me", "buyer", Side.BUY, OrderType.LIMIT, 10, "10"))
    retry = market.submit(order("retry-me", "buyer", Side.BUY, OrderType.LIMIT, 10, "10"))
    assert retry["order_id"] == original["order_id"]
    assert retry["idempotent_replay"] is True
    assert market.db.conn.execute("SELECT count(*) FROM trades").fetchone()[0] == 1


def test_oversell_rejected_without_order(market):
    with pytest.raises(DomainError, match="Insufficient available shares"):
        market.submit(order("bad-sell", "seller", Side.SELL, OrderType.LIMIT, 101, "10"))
    assert market.db.conn.execute("SELECT count(*) FROM orders").fetchone()[0] == 0


def test_market_order_cancels_unfilled_remainder(market):
    market.submit(order("sell", "seller", Side.SELL, OrderType.LIMIT, 5, "10"))
    result = market.submit(order("market-buy", "buyer", Side.BUY, OrderType.MARKET, 10))
    assert result["status"] == "CANCELLED"
    assert result["remaining_qty"] == 0
    assert market.snapshot("buyer", "p1")["position"]["available"] == 5


def test_cancel_releases_order_reservation(market):
    result = market.submit(order("open-buy", "buyer", Side.BUY, OrderType.LIMIT, 10, "10"))
    assert market.snapshot("buyer", "p1")["wallet"]["reserved"] == "100.0"
    cancelled = market.cancel(result["order_id"], "buyer")
    assert cancelled["status"] == "CANCELLED"
    assert market.snapshot("buyer", "p1")["wallet"] == {"available": "1000.0", "reserved": "0.0"}
