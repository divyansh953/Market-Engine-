# Order book

The persisted open-order indexes are the recovery source of truth; the engine can rebuild an in-memory book by sorting open bids descending and asks ascending by price, then ascending by `created_seq`. This reference queries those indexed rows directly, which prioritizes correctness and restart safety over sub-millisecond latency.

Reservations make resting liquidity executable: a limit bid locks `limit_price × remaining_qty` cash, and every sell locks its remaining shares. Price improvement returns unused bid funds immediately. Cancel paths release the residual reservation in the same transaction.

`DELETE /v1/orders/{order_id}?user_id=...` cancels only an open or partially filled order owned by that user. Repeating a successful cancellation is safe; a filled order is rejected and can never execute again.
