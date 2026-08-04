# Service integration contract

This service is designed to run as an independent HTTP backend. Its owning backend communicates through the versioned `/v1` API using a service API key; browser clients should communicate with their owning backend rather than calling the market engine directly.

## Deploy it

Set `MARKET_API_KEY` to a long secret in the deployment secret store, then run:

```bash
docker compose up --build
```

The container listens on port `8000`. `GET /health/live` and `GET /health/ready` do not require credentials and are suitable for orchestrator probes. Every other endpoint requires:

```http
X-Market-Api-Key: <your shared secret>
X-Request-ID: <unique request correlation id>
```

The service returns `X-Request-ID` on every response. Supply a unique `request_id` in every `POST /v1/orders` body; that ID is the settlement idempotency key, whereas `X-Request-ID` is only for tracing.

## Calling from the owning backend

Bootstrap accounts at provisioning time, then call the market API from server-side code:

```bash
curl -X POST http://market-engine:8000/v1/orders \
  -H "Content-Type: application/json" \
  -H "X-Market-Api-Key: $MARKET_API_KEY" \
  -H "X-Request-ID: 87dc9136-5e49-43b1-95d4-7718c8a22f32" \
  -d '{"request_id":"a44d2cf1-7da0-4ee4-83da-59c562e4a551","user_id":"user-42","player_id":"player-7","side":"BUY","order_type":"LIMIT","quantity":3,"limit_price":"12.50"}'
```

The contract is automatically published by FastAPI at `/docs` and `/openapi.json`.

## Event delivery

The service writes `TradeCreated` and `PriceUpdated` events in the same transaction as settlement. The owning backend polls `GET /v1/events?limit=100`, persists the `event_id` in its own inbox/idempotency table, performs its portfolio/notification work, and only then calls `POST /v1/events/ack` with `{"event_id":"..."}`.

Delivery is **at least once**: an event can be returned again before acknowledgement, or after an owning-backend failure. Deduplicate by `event_id`; never assume exactly-once delivery over HTTP.

## Configuration

| Variable | Purpose |
| --- | --- |
| `MARKET_DATABASE_PATH` | SQLite path for local/single-container deployment. |
| `MARKET_API_KEY` | Required shared service credential in production. |
| `MARKET_ENV` | Set to `production` to fail closed when the key is missing. |
| `MARKET_CORS_ORIGINS` | Comma-separated browser-origin allow list; leave blank for backend-only use. |
| `MARKET_CLOSED` | `true` rejects new orders with HTTP 409. |

For multi-instance production, replace SQLite and `PlayerLockManager` with PostgreSQL plus fenced Redis locks before scaling beyond one process.
