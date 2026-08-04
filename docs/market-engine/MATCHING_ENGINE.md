# Matching engine

Each `player_id` is a single matching partition. The engine obtains its player lock, starts a database transaction, reserves funds or shares, inserts the incoming order, and repeatedly selects the best compatible resting order. The match price is the resting order's limit price.

FIFO is defined by `(price, created_seq)`. A price crossing limit order can partially fill and remain open. A market order consumes available opposite liquidity, then its remainder is cancelled and any unused reservation is released. A fill atomically updates both orders, two wallets/positions, trade records, immutable double-entry ledger rows, the last price, and transactional outbox events.

For a horizontally scaled deployment, use a Redis lease keyed `lock:player:{player_id}` with renewal plus a fencing token. Database writes must reject an older fencing token. PostgreSQL transactions should use `SELECT ... FOR UPDATE` on the player market and affected balances.
