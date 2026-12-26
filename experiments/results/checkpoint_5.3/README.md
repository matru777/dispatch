# Checkpoint 5.3 verification

Run this from the project root with PostgreSQL, Redis and the local Compose Kafka broker running, the database environment loaded, and the optional Kafka client installed.

```powershell
.\.venv\Scripts\python.exe -m experiments.verify_delivery_assignment_pipeline experiments/results/checkpoint_5.3/latency.json
```

The experiment used a disposable database, an isolated three-partition source topic, DLQ and consumer group, and disposable Redis GEO keys. It sent in-process ASGI `READY` requests to the real API and ran the real outbox relay, Kafka consumer, and two independent assignment-worker loops with separate PostgreSQL pools. It loaded 34 synthetic orders and 34 nearby partners and used a 120-second location freshness window. The timed phases ran after recovery checks, with no preexisting job backlog.

Latency is PostgreSQL `assigned_at` minus the order history's `READY` timestamp. The measurement includes the outbox relay, broker, consumer scheduling and job claim. It excludes external HTTP network time and ends at the assignment's database timestamp. The test observed each job only after it committed. p95 uses the nearest rank, which is the maximum for the seven-point sequential sample.

| Workload | Orders | Median (ms) | p95 (ms) |
| --- | ---: | ---: | ---: |
| One order at a time | 7 | 444.513 | 475.626 |
| One concurrent burst | 24 | 647.453 | 816.626 |

These numbers describe one local run with polling and synthetic data. [Raw samples](latency.json)

## Recovery and contention

- The relay attempted a Kafka connection to an unreachable local endpoint. The API returned `200` for READY and left its outbox event unpublished. The normal relay and consumer recovered it. Two jobs were durable before the first assignment worker started.
- A subprocess exited with status 23 after committing a claim with a two-second experimental lease. A replacement worker logged `PoolTimeout` while the disposable database refused new connections. After connections were restored, it reclaimed the job and completed it on attempt 2. The measured READY-to-assignment time for this separate fault case was 6,591.646 ms. The normal runtime lease is 30 seconds.
- All 34 orders ended with unique active partners, including the three untimed setup and recovery orders. Regression tests separately raced four assignment workers and a manual request, forced duplicate READY events and a database constraint failure, simulated a Redis connection failure, and exercised the capped no-partner retry.

The experiment removed its disposable database, Kafka topics and group, and Redis keys.
