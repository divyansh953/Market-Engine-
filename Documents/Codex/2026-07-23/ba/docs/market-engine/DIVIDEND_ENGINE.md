# Dividend engine integration

Dividend processing must take a holdings snapshot at a declared cutoff. During the snapshot window, set the player market status to `HALTED`, wait for active leases to drain, and read settled `positions.available + positions.reserved` from the same database snapshot. A dividend service writes separate immutable ledger rows; it must not mutate market trade ledger rows.

Resume the market only after snapshot confirmation. This prevents an in-flight trade from appearing in neither—or both—snapshots.
