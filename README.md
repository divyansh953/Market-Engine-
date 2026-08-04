# FieldYield Market Engine

Independent, versioned HTTP backend for a strongly consistent, price-time-priority trading engine. It accepts limit and market orders, settles fills atomically, maintains an immutable ledger and outbox, and makes retries idempotent.

## Guarantees

- One in-process lock per player; no concurrent matching for a player.
- A single SQLite transaction updates orders, wallets, positions, trades, ledger entries, and the outbox.
- `request_id` is unique: retrying a request returns the original order without a second execution.
- Funds and shares are reserved when a resting limit order is accepted; no overselling or negative wallet balance.
- Orders at the same price execute first-in, first-out. Execution price is the resting order's price.
- Market orders never rest: their unfilled quantity is cancelled.

## Quick start

```bash
python -m venv .venv
. .venv/Scripts/Activate.ps1  # PowerShell
pip install -e ".[dev]"
uvicorn market_engine.api:create_app --factory --reload
```

Create an account, then submit orders:

```bash
curl -X POST http://127.0.0.1:8000/v1/users/alice/bootstrap -H "content-type: application/json" -d '{"cash":"10000","positions":{"player-7":100}}'
curl -X POST http://127.0.0.1:8000/v1/orders -H "content-type: application/json" -d '{"request_id":"11111111-1111-4111-8111-111111111111","user_id":"alice","player_id":"player-7","side":"SELL","order_type":"LIMIT","quantity":10,"limit_price":"12.50"}'
```

Run `pytest` for the matching, idempotency, oversell, atomic settlement, and market-order tests.

## Deployment notes

This repository uses SQLite for a deterministic local reference and test suite. The service boundary is deliberately isolated in `Database`; production deployment should replace it with the supplied PostgreSQL schema/migration runner and distributed `RedisLockManager`. Do not run multiple API instances with the in-process lock manager. Health endpoints are `/health/live` and `/health/ready`.

See [architecture](docs/market-engine/MATCHING_ENGINE.md), [order book](docs/market-engine/ORDERBOOK.md), [market maker](docs/market-engine/MARKET_MAKER.md), and [dividend integration](docs/market-engine/DIVIDEND_ENGINE.md).

## Integrating with another backend

Run this service separately and have your primary backend call the authenticated `/v1` API. It should then consume the transactional outbox events to update its own portfolio, notification, and analytics services. The complete call and event-delivery contract is in [the integration guide](docs/integration/README.md).
