# Checkpoint 2.4 concurrent state transitions

## Method

The lifecycle tests send two `PATCH /orders/{order_id}/status` requests through HTTPX’s in-process ASGI transport. FastAPI uses its normal async Psycopg pool and PostgreSQL 17.11 in Docker Desktop at `READ COMMITTED`. Each scenario uses a fresh order with two menu items and stock reserved from `[20, 20]` to `[18, 17]`.

A separate PostgreSQL transaction holds the order row with `SELECT ... FOR UPDATE`. The test identifies the two pooled backends and confirms both are waiting on a lock before releasing the row. Timing starts immediately before the lock holder commits and ends when both HTTP responses have returned. The timings exclude fixture setup, the initial lock wait, database assertions, and cleanup. These are local correctness trials with an in-process client.

Trial 1 ran in the full integration suite. Trials 2 and 3 used the two cases below.

```powershell
.\.venv\Scripts\python.exe -m unittest -v tests.test_order_lifecycle.OrderLifecycleTests.test_concurrent_acceptance_and_cancellation_from_placed tests.test_order_lifecycle.OrderLifecycleTests.test_concurrent_cancellations_restore_stock_once
```

## Observed results

| Competing requests | Trial | Waiting PostgreSQL PIDs | Winner | HTTP responses in request order | Final stock A / B | Seconds after release |
| --- | ---: | --- | --- | --- | --- | ---: |
| Accept and cancel, both expecting `PLACED` | 1 | 41135, 41134 | `ACCEPTED` | `200` / `409` | 18 / 17 | 0.020 |
| Accept and cancel, both expecting `PLACED` | 2 | 41182, 41183 | `ACCEPTED` | `200` / `409` | 18 / 17 | 0.025 |
| Accept and cancel, both expecting `PLACED` | 3 | 41214, 41213 | `ACCEPTED` | `200` / `409` | 18 / 17 | 0.024 |
| Two cancellations, both expecting `ACCEPTED` | 1 | 41143, 41144 | `CANCELLED` | `200` / `409` | 20 / 20 | 0.036 |
| Two cancellations, both expecting `ACCEPTED` | 2 | 41190, 41189 | `CANCELLED` | `200` / `409` | 20 / 20 | 0.039 |
| Two cancellations, both expecting `ACCEPTED` | 3 | 41220, 41221 | `CANCELLED` | `200` / `409` | 20 / 20 | 0.030 |

Every race produced one successful transition and one conflict. The acceptance races appended one `ACCEPTED` event and kept stock reserved. The double-cancellation races appended one `CANCELLED` event and restored each item exactly once. The state machine allows either request in the first race to win, depending on which update acquires the row lock first. No unexpected responses, deadlocks, or timeouts occurred in these six races.

## Rollback and regression checks

- A temporary constraint rejected the `CANCELLED` history insert after the status update and stock writes. The transaction rolled back to `PLACED`, stock remained `[18, 17]`, and history still held only `PLACED`. A retry after removing the constraint restored both items and appended one event.
- The full `PLACED → ACCEPTED → PREPARING → READY → OUT_FOR_DELIVERY → DELIVERED` lifecycle recorded all six events in sequence. The initial event used the order creation timestamp. PostgreSQL rejected invalid status values in both tables.
- A temporary pre-migration order gained exactly one `PLACED` event with its original timestamp. A second setup run preserved the order and the single event.
- All 34 integration tests passed, including 27 from earlier checkpoints. The 8 HTTP read tests took 0.673 seconds. The 26 pool, order, and lifecycle tests took 14.500 seconds. Targeted trials 2 and 3 took 1.028 and 1.043 seconds, including setup and cleanup.
- All existing customer, restaurant, menu, and order rows matched their pre-migration fingerprints after test cleanup. Total demo stock remained 1,200, and zero test orders, items, or history rows remained. The standalone database checks and `pip check` passed.
