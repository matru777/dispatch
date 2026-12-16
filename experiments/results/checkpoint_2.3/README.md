# Checkpoint 2.3 concurrency verification

## Method

The order tests dispatch a burst of `POST /orders` requests with `asyncio.gather` and an in-process HTTPX ASGI transport. Requests pass through FastAPI, use the normal Psycopg async pool of 2–10 connections, and write to PostgreSQL 17.11 in Docker Desktop at the default `READ COMMITTED` isolation level. Timing uses `perf_counter` from dispatch until all responses return. It excludes fixture setup, result queries, and cleanup. The timings cover the application and database on this workstation, without an external network or Uvicorn in the timed path.

- **Single item** starts item A at 10 units. One hundred requests each ask for one unit of A. Fixture item B starts at 20 and is unrequested.
- **Overlapping items** starts A at 12 and B at 7. Forty requests each ask for one unit of both. Twenty send A then B, and twenty send B then A. The implementation updates rows in ascending ID order regardless of request order.

Each run uses fresh customer, restaurant, and menu fixtures. Tests verify the response counts and inventory-specific `409` messages, then query committed order headers, line-item quantities, and remaining stock. Pool waits count requests queued for a connection. Trial 1 ran in the full integration suite. Trials 2 and 3 reran the two concurrency cases.

```powershell
.\.venv\Scripts\python.exe -m unittest -v tests.test_orders.OrderIntegrationTests.test_concurrent_orders_do_not_oversell tests.test_orders.OrderIntegrationTests.test_concurrent_overlapping_orders_lock_items_in_id_order
```

## Observed results

| Scenario | Trial | Batch time (s) | `201` | Stock `409` | Units sold A / B | Stock left A / B | Oversold units | Pool waits | Unexpected responses |
| --- | ---: | ---: | ---: | ---: | --- | --- | ---: | ---: | ---: |
| Single item | 1 | 0.723 | 10 | 90 | 10 / 0 | 0 / 20 | 0 | 98 | 0 |
| Single item | 2 | 0.734 | 10 | 90 | 10 / 0 | 0 / 20 | 0 | 98 | 0 |
| Single item | 3 | 0.768 | 10 | 90 | 10 / 0 | 0 / 20 | 0 | 98 | 0 |
| Overlapping items | 1 | 0.533 | 7 | 33 | 7 / 7 | 5 / 0 | 0 | 38 | 0 |
| Overlapping items | 2 | 0.577 | 7 | 33 | 7 / 7 | 5 / 0 | 0 | 38 | 0 |
| Overlapping items | 3 | 0.576 | 7 | 33 | 7 / 7 | 5 / 0 | 0 | 38 | 0 |

Committed order counts matched `201` counts in all six batches. No deadlocks, timeouts, or unexpected failures occurred in these bursts. The targeted suites took 1.998 and 2.002 seconds including setup, assertions, and cleanup.

## Rollback and data checks

- Stock of exactly three units could be purchased in full. A request for four received `409` and preserved all three units. The menu response showed zero after the exact-stock purchase.
- A shortage on the second item rolled back the deduction on the first. A separate test forced a PostgreSQL constraint failure on the second item insert and verified both stock counts were restored and no order header or lines persisted.
- An unavailable item returned `409` with no stock change. PostgreSQL rejected a direct attempt to set negative stock.
- All 27 integration tests passed. The eight HTTP read tests took 0.507 seconds and the 19 pool and order tests took 11.344 seconds. The standalone database checks and `pip check` also passed.
- Applying setup twice produced the same stock and row snapshots. After the tests, the three customers, ten restaurants, and 60 menu items matched their post-migration snapshots, with 1,200 units of total demo stock and zero test orders or order items remaining. SHA-256 of the ordered menu rows including stock was `5228cb5a4a9ad8e2f86739a6e87c17469240b53c7ac4f74e0b7a1a67da48d44a` before and after the tests.
