# Market maker integration

Market makers submit the same idempotent limit-order API as retail participants. A maker policy service should calculate a fair value, enforce inventory limits, and only quote when its configured spread threshold is met. That policy is deliberately outside the matching engine; the engine applies no special priority or settlement exception to maker orders.

Use a unique request ID per quote replacement and cancel stale quotes before publishing a new pair. Apply per-player rate limits at the API gateway.
