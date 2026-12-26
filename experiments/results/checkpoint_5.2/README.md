# Checkpoint 5.2 verification

## Candidate discovery

Run from the project root with the local PostgreSQL and Redis settings loaded.

```powershell
.\.venv\Scripts\python.exe -m experiments.benchmark_delivery_geo experiments/results/checkpoint_5.2/search.json
```

The benchmark loaded 10,000 available synthetic partners on a fixed grid into a temporary PostgreSQL table and an isolated Redis GEO key. The table used the production column and index definitions. The center stayed fixed, and Redis returned 16 IDs within 5 km. The verified Redis and PostgreSQL-only paths returned the same closest eligible partner on every iteration. The benchmark removed its Redis key and closed the connection that owned the temporary table.

Each path ran 20 warm-ups and 150 measured iterations in a rotating order. Results are elapsed client-side times in milliseconds, with nearest-rank p95. Connections were reused. The benchmark measures discovery before assignment and excludes HTTP, transaction writes, retries, lock contention, and new connection setup.

| Search path | Median (ms) | p95 (ms) |
| --- | ---: | ---: |
| Redis GEOSEARCH only | 2.1939 | 2.8991 |
| Redis GEOSEARCH plus PostgreSQL verification | 4.3451 | 5.7214 |
| PostgreSQL distance scan | 4.6755 | 7.4185 |

These results describe a single warm local run on a uniform grid. Denser matches or a stale index can change the comparison. [Raw samples](search.json)

## Assignment contention

Run `.\.venv\Scripts\python.exe -m unittest -v tests.test_delivery_assignments`. Tests send concurrent ASGI requests with real PostgreSQL and Redis and check active rows directly.

| Workload | HTTP 201 | HTTP 409 | Active assignments | Duplicate active assignments |
| --- | ---: | ---: | ---: | ---: |
| Eight distinct READY orders competing for one partner | 1 | 7 | 1 | 0 |
| Eight requests for the same READY order with two eligible partners | 1 | 7 | 1 | 0 |

The test fixtures remove their assignments, partners, orders and isolated Redis keys.
