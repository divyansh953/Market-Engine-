from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path


SCHEMA = '''
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS users (user_id TEXT PRIMARY KEY, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS wallets (
  user_id TEXT PRIMARY KEY REFERENCES users(user_id), available TEXT NOT NULL, reserved TEXT NOT NULL DEFAULT '0',
  CHECK (CAST(available AS REAL) >= 0), CHECK (CAST(reserved AS REAL) >= 0)
);
CREATE TABLE IF NOT EXISTS positions (
  user_id TEXT NOT NULL REFERENCES users(user_id), player_id TEXT NOT NULL, available INTEGER NOT NULL DEFAULT 0, reserved INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (user_id, player_id), CHECK (available >= 0), CHECK (reserved >= 0)
);
CREATE TABLE IF NOT EXISTS markets (player_id TEXT PRIMARY KEY, status TEXT NOT NULL DEFAULT 'OPEN', last_price TEXT, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS orders (
  order_pk INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT NOT NULL UNIQUE, request_id TEXT NOT NULL UNIQUE, user_id TEXT NOT NULL REFERENCES users(user_id), player_id TEXT NOT NULL REFERENCES markets(player_id),
  side TEXT NOT NULL CHECK(side IN ('BUY','SELL')), order_type TEXT NOT NULL CHECK(order_type IN ('LIMIT','MARKET')),
  quantity INTEGER NOT NULL CHECK(quantity > 0), remaining_qty INTEGER NOT NULL CHECK(remaining_qty >= 0), limit_price TEXT,
  reserved_amount TEXT NOT NULL DEFAULT '0', status TEXT NOT NULL CHECK(status IN ('OPEN','PARTIALLY_FILLED','FILLED','CANCELLED','REJECTED')),
  created_seq INTEGER UNIQUE, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CHECK ((order_type = 'LIMIT' AND limit_price IS NOT NULL) OR (order_type = 'MARKET' AND limit_price IS NULL))
);
CREATE INDEX IF NOT EXISTS open_bids ON orders(player_id, status, side, limit_price DESC, created_seq ASC);
CREATE INDEX IF NOT EXISTS open_asks ON orders(player_id, status, side, limit_price ASC, created_seq ASC);
CREATE TABLE IF NOT EXISTS trades (
  trade_id TEXT PRIMARY KEY, player_id TEXT NOT NULL, buy_order_id TEXT NOT NULL REFERENCES orders(order_id), sell_order_id TEXT NOT NULL REFERENCES orders(order_id),
  quantity INTEGER NOT NULL CHECK(quantity > 0), price TEXT NOT NULL, executed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(buy_order_id, sell_order_id, quantity, price, executed_at)
);
CREATE TABLE IF NOT EXISTS ledger_entries (
  entry_id TEXT PRIMARY KEY, trade_id TEXT NOT NULL REFERENCES trades(trade_id), user_id TEXT NOT NULL REFERENCES users(user_id),
  account TEXT NOT NULL, amount TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS outbox_events (
  event_id TEXT PRIMARY KEY, event_type TEXT NOT NULL, aggregate_id TEXT NOT NULL, payload TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, published_at TEXT
);
'''


class Database:
    def __init__(self, path: str = ":memory:") -> None:
        self.path = path
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._lock = threading.RLock()
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.executescript(SCHEMA)

    @contextmanager
    def transaction(self):
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
            except Exception:
                self.conn.rollback()
                raise
            else:
                self.conn.commit()
