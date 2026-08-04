from __future__ import annotations

import json
import uuid
from decimal import Decimal, InvalidOperation, ROUND_DOWN

from .db import Database
from .domain import DomainError, NewOrder, OrderType, Side
from .locks import PlayerLockManager

ZERO = Decimal("0")
CENT = Decimal("0.0001")


def money(value: Decimal | str) -> Decimal:
    try:
        result = Decimal(str(value)).quantize(CENT)
    except (InvalidOperation, ValueError) as exc:
        raise DomainError("INVALID_PRICE", "Price must be a decimal amount", 422) from exc
    if result < ZERO:
        raise DomainError("INVALID_PRICE", "Price cannot be negative", 422)
    return result


def decimal(row_value: str) -> Decimal:
    return Decimal(row_value)


class MarketService:
    def __init__(self, db: Database, *, market_open: bool = True, max_quantity: int = 1_000_000) -> None:
        self.db, self.market_open, self.max_quantity = db, market_open, max_quantity
        self.locks = PlayerLockManager()

    def bootstrap_user(self, user_id: str, cash: Decimal, positions: dict[str, int]) -> None:
        if not user_id:
            raise DomainError("INVALID_USER", "user_id is required", 422)
        cash = money(cash)
        if any(quantity < 0 for quantity in positions.values()):
            raise DomainError("INVALID_POSITION", "Position cannot be negative", 422)
        with self.db.transaction() as conn:
            conn.execute("INSERT OR IGNORE INTO users(user_id) VALUES (?)", (user_id,))
            conn.execute("INSERT OR IGNORE INTO wallets(user_id, available, reserved) VALUES (?, ?, '0')", (user_id, str(cash)))
            for player_id, quantity in positions.items():
                conn.execute("INSERT OR IGNORE INTO markets(player_id) VALUES (?)", (player_id,))
                conn.execute("INSERT OR IGNORE INTO positions(user_id, player_id, available, reserved) VALUES (?, ?, ?, 0)", (user_id, player_id, quantity))

    def submit(self, order: NewOrder) -> dict:
        self._validate(order)
        with self.locks.acquire(order.player_id):
            with self.db.transaction() as conn:
                previous = conn.execute("SELECT * FROM orders WHERE request_id = ?", (order.request_id,)).fetchone()
                if previous:
                    return self._order_dict(previous, idempotent=True)
                self._ensure_market(conn, order.player_id)
                self._ensure_user(conn, order.user_id)
                order_id = str(uuid.uuid4())
                reserve = self._reserve(conn, order)
                conn.execute(
                    """INSERT INTO orders(order_id, request_id, user_id, player_id, side, order_type, quantity, remaining_qty, limit_price, reserved_amount, status, created_seq)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', NULL)""",
                    (order_id, order.request_id, order.user_id, order.player_id, order.side.value, order.order_type.value, order.quantity, order.quantity,
                     str(order.limit_price) if order.limit_price is not None else None, str(reserve)),
                )
                # order_pk is a monotonic insertion sequence; copy it as the externally documented FIFO sequence.
                conn.execute("UPDATE orders SET created_seq = order_pk WHERE order_id = ?", (order_id,))
                incoming = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
                self._match(conn, incoming)
                final = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
                if final["order_type"] == "MARKET" and final["remaining_qty"]:
                    self._cancel_remaining(conn, final)
                    final = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
                return self._order_dict(final)

    def cancel(self, order_id: str, user_id: str) -> dict:
        """Cancel an open order and atomically return its unfilled reservation."""
        with self.db.transaction() as conn:
            order = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
            if not order or order["user_id"] != user_id:
                raise DomainError("ORDER_NOT_FOUND", "Order was not found for this user", 404)
            player_id = order["player_id"]
        # Never take a player lock while holding a database transaction: distributed
        # implementations must preserve the same lock -> transaction ordering.
        with self.locks.acquire(player_id):
            with self.db.transaction() as conn:
                order = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
                if order["user_id"] != user_id:
                    raise DomainError("ORDER_NOT_FOUND", "Order was not found for this user", 404)
                if order["status"] == "CANCELLED":
                    return self._order_dict(order, idempotent=True)
                if order["status"] == "FILLED":
                    raise DomainError("ORDER_ALREADY_FILLED", "Filled orders cannot be cancelled", 409)
                self._cancel_remaining(conn, order)
                return self._order_dict(conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone())

    def _validate(self, order: NewOrder) -> None:
        if not self.market_open:
            raise DomainError("MARKET_CLOSED", "Market is closed", 409)
        if not order.request_id or len(order.request_id) > 128:
            raise DomainError("INVALID_REQUEST_ID", "request_id is required and must be <= 128 characters", 422)
        if not order.user_id or not order.player_id:
            raise DomainError("INVALID_ORDER", "user_id and player_id are required", 422)
        if order.quantity <= 0 or order.quantity > self.max_quantity:
            raise DomainError("INVALID_QUANTITY", f"quantity must be 1..{self.max_quantity}", 422)
        if order.order_type is OrderType.LIMIT:
            if order.limit_price is None or money(order.limit_price) <= ZERO:
                raise DomainError("INVALID_PRICE", "Limit orders require a positive limit_price", 422)
        elif order.limit_price is not None:
            raise DomainError("INVALID_ORDER", "Market orders cannot include limit_price", 422)

    @staticmethod
    def _ensure_market(conn, player_id: str) -> None:
        conn.execute("INSERT OR IGNORE INTO markets(player_id) VALUES (?)", (player_id,))
        market = conn.execute("SELECT status FROM markets WHERE player_id = ?", (player_id,)).fetchone()
        if market["status"] != "OPEN":
            raise DomainError("MARKET_HALTED", "This player market is not open", 409)

    @staticmethod
    def _ensure_user(conn, user_id: str) -> None:
        if not conn.execute("SELECT 1 FROM wallets WHERE user_id = ?", (user_id,)).fetchone():
            raise DomainError("UNKNOWN_USER", "User wallet does not exist", 422)

    def _reserve(self, conn, order: NewOrder) -> Decimal:
        if order.side is Side.BUY:
            if order.order_type is OrderType.MARKET:
                return ZERO
            required = money(order.limit_price) * order.quantity
            wallet = conn.execute("SELECT available FROM wallets WHERE user_id = ?", (order.user_id,)).fetchone()
            if decimal(wallet["available"]) < required:
                raise DomainError("INSUFFICIENT_FUNDS", "Insufficient available wallet balance", 409)
            conn.execute("UPDATE wallets SET available = CAST(available AS REAL) - ?, reserved = CAST(reserved AS REAL) + ? WHERE user_id = ?", (str(required), str(required), order.user_id))
            return required
        position = conn.execute("SELECT available FROM positions WHERE user_id = ? AND player_id = ?", (order.user_id, order.player_id)).fetchone()
        if not position or position["available"] < order.quantity:
            raise DomainError("INSUFFICIENT_HOLDINGS", "Insufficient available shares", 409)
        conn.execute("UPDATE positions SET available = available - ?, reserved = reserved + ? WHERE user_id = ? AND player_id = ?", (order.quantity, order.quantity, order.user_id, order.player_id))
        return ZERO

    def _match(self, conn, incoming) -> None:
        while incoming["remaining_qty"]:
            resting = self._best_opposite(conn, incoming)
            if not resting or not self._crosses(incoming, resting):
                break
            quantity = min(incoming["remaining_qty"], resting["remaining_qty"])
            price = decimal(resting["limit_price"])
            buy = incoming if incoming["side"] == "BUY" else resting
            sell = incoming if incoming["side"] == "SELL" else resting
            if buy["order_type"] == "MARKET":
                wallet = conn.execute("SELECT available FROM wallets WHERE user_id = ?", (buy["user_id"],)).fetchone()
                affordable = int(decimal(wallet["available"]) / price) if price else 0
                if affordable <= 0:
                    break
                quantity = min(quantity, affordable)
            self._settle(conn, buy, sell, quantity, price)
            incoming = conn.execute("SELECT * FROM orders WHERE order_id = ?", (incoming["order_id"],)).fetchone()

    @staticmethod
    def _best_opposite(conn, incoming):
        opposite = "SELL" if incoming["side"] == "BUY" else "BUY"
        direction = "ASC" if opposite == "SELL" else "DESC"
        return conn.execute(
            f"SELECT * FROM orders WHERE player_id = ? AND side = ? AND status IN ('OPEN','PARTIALLY_FILLED') ORDER BY CAST(limit_price AS REAL) {direction}, created_seq ASC LIMIT 1",
            (incoming["player_id"], opposite),
        ).fetchone()

    @staticmethod
    def _crosses(incoming, resting) -> bool:
        if incoming["order_type"] == "MARKET":
            return True
        incoming_price, resting_price = decimal(incoming["limit_price"]), decimal(resting["limit_price"])
        return incoming_price >= resting_price if incoming["side"] == "BUY" else incoming_price <= resting_price

    def _settle(self, conn, buy, sell, quantity: int, price: Decimal) -> None:
        value = price * quantity
        # Buyer pays exactly the execution price. A resting bid releases its price improvement.
        if buy["order_type"] == "LIMIT":
            held = decimal(buy["limit_price"]) * quantity
            release = held - value
            conn.execute("UPDATE wallets SET reserved = CAST(reserved AS REAL) - ?, available = CAST(available AS REAL) + ? WHERE user_id = ?", (str(held), str(release), buy["user_id"]))
        else:
            wallet = conn.execute("SELECT available FROM wallets WHERE user_id = ?", (buy["user_id"],)).fetchone()
            if decimal(wallet["available"]) < value:
                raise DomainError("INSUFFICIENT_FUNDS", "Insufficient wallet balance during market fill", 409)
            conn.execute("UPDATE wallets SET available = CAST(available AS REAL) - ? WHERE user_id = ?", (str(value), buy["user_id"]))
        conn.execute("UPDATE wallets SET available = CAST(available AS REAL) + ? WHERE user_id = ?", (str(value), sell["user_id"]))
        conn.execute("UPDATE positions SET reserved = reserved - ? WHERE user_id = ? AND player_id = ?", (quantity, sell["user_id"], buy["player_id"]))
        conn.execute("INSERT INTO positions(user_id, player_id, available, reserved) VALUES (?, ?, ?, 0) ON CONFLICT(user_id, player_id) DO UPDATE SET available = available + excluded.available", (buy["user_id"], buy["player_id"], quantity))
        self._fill_order(conn, buy, quantity, (decimal(buy["limit_price"]) * quantity) if buy["order_type"] == "LIMIT" else ZERO)
        self._fill_order(conn, sell, quantity, ZERO)
        trade_id = str(uuid.uuid4())
        conn.execute("INSERT INTO trades(trade_id, player_id, buy_order_id, sell_order_id, quantity, price) VALUES (?, ?, ?, ?, ?, ?)", (trade_id, buy["player_id"], buy["order_id"], sell["order_id"], quantity, str(price)))
        for user_id, account, amount in ((buy["user_id"], "CASH", -value), (buy["user_id"], "SHARES", Decimal(quantity)), (sell["user_id"], "CASH", value), (sell["user_id"], "SHARES", Decimal(-quantity))):
            conn.execute("INSERT INTO ledger_entries(entry_id, trade_id, user_id, account, amount) VALUES (?, ?, ?, ?, ?)", (str(uuid.uuid4()), trade_id, user_id, account, str(amount)))
        conn.execute("UPDATE markets SET last_price = ?, updated_at = CURRENT_TIMESTAMP WHERE player_id = ?", (str(price), buy["player_id"]))
        payload = json.dumps({"trade_id": trade_id, "player_id": buy["player_id"], "price": str(price), "quantity": quantity})
        conn.execute("INSERT INTO outbox_events(event_id, event_type, aggregate_id, payload) VALUES (?, 'TradeCreated', ?, ?)", (str(uuid.uuid4()), trade_id, payload))
        conn.execute("INSERT INTO outbox_events(event_id, event_type, aggregate_id, payload) VALUES (?, 'PriceUpdated', ?, ?)", (str(uuid.uuid4()), buy["player_id"], payload))

    @staticmethod
    def _fill_order(conn, order, quantity: int, reserved_reduction: Decimal) -> None:
        remaining = order["remaining_qty"] - quantity
        status = "FILLED" if remaining == 0 else "PARTIALLY_FILLED"
        conn.execute("UPDATE orders SET remaining_qty = ?, reserved_amount = CAST(reserved_amount AS REAL) - ?, status = ? WHERE order_id = ?", (remaining, str(reserved_reduction), status, order["order_id"]))

    def _cancel_remaining(self, conn, order) -> None:
        remaining = order["remaining_qty"]
        if order["side"] == "SELL":
            conn.execute("UPDATE positions SET reserved = reserved - ?, available = available + ? WHERE user_id = ? AND player_id = ?", (remaining, remaining, order["user_id"], order["player_id"]))
        elif order["order_type"] == "LIMIT":
            held = decimal(order["reserved_amount"])
            conn.execute("UPDATE wallets SET reserved = CAST(reserved AS REAL) - ?, available = CAST(available AS REAL) + ? WHERE user_id = ?", (str(held), str(held), order["user_id"]))
        conn.execute("UPDATE orders SET remaining_qty = 0, reserved_amount = '0', status = 'CANCELLED' WHERE order_id = ?", (order["order_id"],))

    @staticmethod
    def _order_dict(row, *, idempotent: bool = False) -> dict:
        return {"order_id": row["order_id"], "request_id": row["request_id"], "player_id": row["player_id"], "side": row["side"], "order_type": row["order_type"], "quantity": row["quantity"], "remaining_qty": row["remaining_qty"], "limit_price": row["limit_price"], "status": row["status"], "idempotent_replay": idempotent}

    def snapshot(self, user_id: str, player_id: str) -> dict:
        wallet = self.db.conn.execute("SELECT available, reserved FROM wallets WHERE user_id = ?", (user_id,)).fetchone()
        position = self.db.conn.execute("SELECT available, reserved FROM positions WHERE user_id = ? AND player_id = ?", (user_id, player_id)).fetchone()
        return {"wallet": dict(wallet) if wallet else None, "position": dict(position) if position else {"available": 0, "reserved": 0}}

    def get_order(self, order_id: str, user_id: str | None = None) -> dict:
        order = self.db.conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
        if not order or (user_id and order["user_id"] != user_id):
            raise DomainError("ORDER_NOT_FOUND", "Order was not found", 404)
        return self._order_dict(order)

    def pending_events(self, limit: int = 100) -> list[dict]:
        """Return events for at-least-once delivery to the owning backend.

        Consumers must persist `event_id` before acknowledgement: an event may be
        returned again if their process crashes between processing and acking it.
        """
        rows = self.db.conn.execute(
            "SELECT event_id, event_type, aggregate_id, payload, created_at FROM outbox_events WHERE published_at IS NULL ORDER BY rowid ASC LIMIT ?",
            (limit,),
        ).fetchall()
        return [{**dict(row), "payload": json.loads(row["payload"])} for row in rows]

    def acknowledge_event(self, event_id: str) -> None:
        with self.db.transaction() as conn:
            result = conn.execute("UPDATE outbox_events SET published_at = CURRENT_TIMESTAMP WHERE event_id = ? AND published_at IS NULL", (event_id,))
            if result.rowcount == 0:
                if not conn.execute("SELECT 1 FROM outbox_events WHERE event_id = ?", (event_id,)).fetchone():
                    raise DomainError("EVENT_NOT_FOUND", "Event was not found", 404)
