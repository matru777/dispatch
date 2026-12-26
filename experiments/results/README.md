# Dispatch benchmark results

Results below are from local, disposable workloads. The HTTP, assignment throughput, and tracking runs used one Windows 11 laptop with an Intel Core i7-14650HX (16 cores, 24 logical threads), 15.71 GiB of usable RAM, and Python 3.12.8. Uvicorn and the client ran on the host. PostgreSQL, Redis, and Kafka ran in Docker Desktop. The separate Compose verification used Docker Engine 28.5.1 and Compose 2.40.2. The runs exercise correctness and relative performance on one machine.

## Reproduce the host workloads

Follow the [host setup](../../docs/LOCAL_DEVELOPMENT.md#host-development) and start PostgreSQL, Redis, and Kafka. Run from the repository root using the virtual environment and loaded database settings. The scripts create disposable fixtures. Pick fresh output filenames for repeated runs.

```powershell
New-Item -ItemType Directory -Force experiments/results/local | Out-Null
.\.venv\Scripts\python.exe -m experiments.benchmark_http_workloads --seconds 5 --concurrency 12 --output experiments/results/local/http.json
.\.venv\Scripts\python.exe -m experiments.verify_delivery_assignment_pipeline experiments/results/local/assignment.json
.\.venv\Scripts\python.exe -m experiments.verify_delivery_tracking experiments/results/local/tracking.json
.\.venv\Scripts\python.exe -m experiments.benchmark_delivery_geo experiments/results/local/geo.json
```

## Redis reads and inventory contention

Twelve asynchronous clients alternated restaurant detail and menu reads over persistent loopback connections. Each read path ran for about five seconds through one Uvicorn process. Throughput includes all responses. Latency is measured by the client, with nearest-rank p95 and p99.

| Workload | Requests | Requests/s | Median ms | p95 ms | p99 ms | Unexpected errors |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Warm Redis reads | 6,610 | 1,320.42 | 8.92 | 10.46 | 12.44 | 0% |
| Uncached reads | 5,309 | 1,060.47 | 11.00 | 13.11 | 20.09 | 0% |
| Concurrent order burst | 60 | 245.49 | 202.23 | 235.07 | 237.95 | 0% |

The order burst used unique idempotency keys and 12 units of a single item. It yielded 12 orders, 48 expected inventory conflicts, and zero stock. When Redis was unreachable, a menu read returned `200`, an order with an existing JWT returned `201`, and password login returned `503`. [Raw HTTP samples](http/restaurant-reads-and-orders.json)

Separate in-process ASGI regression runs used PostgreSQL 17.11 at Read Committed and an async pool of 2–10 connections. Each batch starts with a fresh fixture. The single-item run sends 100 orders against 10 units. The overlapping run sends 40 orders for the same two items in opposite order, with 12 and 7 units available.

| Workload | Batch durations (seconds) | Per-run outcomes | Final stock | Oversold |
| --- | --- | --- | --- | ---: |
| Single item | 0.723, 0.734, 0.768 | 10 orders, 90 conflicts | 0 | 0 |
| Two overlapping items | 0.533, 0.577, 0.576 | 7 orders, 33 conflicts | 5 and 0 | 0 |

There were zero unexpected responses across the six batches. Order rows and quantities were checked after commit. The timers include in-process request dispatch and database I/O and exclude setup, cleanup, and an external HTTP hop. Reproduce with the [inventory regression cases](../../tests/test_orders.py):

```powershell
.\.venv\Scripts\python.exe -m unittest -v tests.test_orders.OrderIntegrationTests.test_concurrent_orders_do_not_oversell tests.test_orders.OrderIntegrationTests.test_concurrent_overlapping_orders_lock_items_in_id_order
```

For cold-cache contention, each variant ran three 100-request bursts in-process, with the cache cleared between bursts and an artificial 250 ms retrieval delay. With the cache-aside baseline there were 300 database retrievals. With lease-based miss coalescing there were 3. Pooled p95 was 1,136.58 ms and 1,182.10 ms respectively, with no errors. This workload isolates database load from overlapping misses and does not establish a latency improvement. Current code reproduces the coalesced path. Changing the label alone does not recreate the historical baseline. [Baseline data](cache/stampede-cache-aside.json) · [Coalesced data](cache/stampede-coalesced.json)

```powershell
$env:REDIS_URL = 'redis://127.0.0.1:56379/13'
$env:REDIS_CACHE_TTL_SECONDS = '60'
$env:REDIS_CACHE_TTL_JITTER_SECONDS = '0'
.\.venv\Scripts\python.exe -m experiments.benchmark_stampede --label protected --output experiments/results/local/stampede.json
```

## Assignment concurrency and tracking

The assignment workload sent authenticated READY transitions through the outbox, Kafka, and two assignment-worker loops. Latency runs from the READY history timestamp to the committed assignment. There were **34 distinct active riders for 34 assignments**, including setup and recovery orders. Orders could become READY while the broker was down, and their pending events published after recovery. A separate lease-recovery run assigned the order on attempt two after a worker exited during its claim and the disposable database temporarily refused new connections. [Load samples](dispatch/assignment-load.json) · [Lease recovery samples](dispatch/assignment-lease-recovery.json)

Tracking measures the time from starting an authenticated rider PATCH until a customer socket on a different Uvicorn instance decoded the update. Two subscribers were active and 10 warm-ups preceded the measured samples. During an unreachable Redis test, PostgreSQL polling still delivered the latest position. Delivery completion left zero subscribers. [Raw tracking samples](tracking/cross-instance-latency.json)

| Workload | Samples | Completions/s | Median ms | p95 ms | p99 ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| Sequential READY to assignment | 7 | 2.02 | 437.55 | 472.68 | 472.68 |
| Concurrent READY to assignment | 24 | 35.41 | 427.71 | 488.16 | 498.66 |
| PATCH to remote WebSocket | 50 | 79.16 | 10.74 | 15.35 | 85.95 |

The measured workloads had zero unexpected errors. Small samples make nearest-rank tail values sensitive to individual slow requests. Timings include local scheduling and, for assignments, worker polling.

A separate GEO workload loaded 10,000 synthetic riders on a fixed grid, then rotated search methods for 150 iterations each after 20 warm-ups. Both verified search methods selected the same rider. GEO plus PostgreSQL verification measured 4.3451 ms median and 5.7214 ms p95. The PostgreSQL distance scan measured 4.6755 ms median and 7.4185 ms p95. Discovery timings exclude assignment transactions and HTTP. [GEO discovery samples](dispatch/geo-discovery.json)

## Infrastructure failure verification

The [Compose runtime probe](../verify_container_runtime.py) used two FastAPI replicas behind Nginx and disposable backing services. It observed:

| Scenario | Observed outcome |
| --- | --- |
| Shared idempotency and inventory | Eight identical requests replayed one order and one outbox event. A separate 12-way purchase burst sold three units and returned nine inventory conflicts. |
| Shared rate limit | A four-token bucket admitted four of 12 simultaneous requests across both replicas. Spoofed forwarding headers did not change the budget. |
| Assignment recovery | One of six competing requests assigned the eligible rider. Restarting the job worker processed a pending assignment and the database showed no duplicate active rider. |
| Kafka and Redis outages | One committed order stayed pending until Kafka recovered. With Redis stopped, both replicas served restaurant reads and an authenticated order committed. |
| Persistence | PostgreSQL order count and totals matched after restart. Kafka end offsets stayed unchanged and six stored event payloads matched across a broker restart. |

To reproduce, use the [Docker runtime instructions](../../docs/LOCAL_DEVELOPMENT.md#docker-runtime) with `POSTGRES_DB=dispatch_demo`, a `dispatch-benchmark-verify` project name, and `--profile balanced`. Set `DELIVERY_LOCATION_FRESHNESS_SECONDS=300` and leave the ordinary rate limiter disabled. [Provision fresh accounts](../../frontend/README.md#tests-and-disposable-browser-demo) into the ignored JSON file. The probe writes orders and restarts services, so use only this disposable stack. Run each command once against fresh state.

```powershell
.\.venv\Scripts\python.exe -m experiments.verify_container_runtime --project dispatch-benchmark-verify --env-file .env.runtime --accounts frontend/.demo/container-accounts.json
.\.venv\Scripts\python.exe -m experiments.verify_container_runtime --project dispatch-benchmark-verify --env-file .env.runtime --rate-only
```

Separate fault-injection runs retained [outbox replay measurements](event-recovery/outbox-replay.json) and [consumer recovery observations](event-recovery/consumer-recovery.json). The former included 21 orders committed during broker unavailability and one duplicate event after an acknowledgment-to-mark crash. The latter verified duplicate suppression, deferred source offsets while DLQ publishing failed, and progress once PostgreSQL was restored. The [outbox tests](../../tests/test_outbox_relay.py) and [consumer tests](../../tests/test_order_event_consumers.py) reproduce the corresponding invariants.

The [token bucket benchmark](../benchmark_rate_limit.py) sent three 300-request trials with a capacity of 30 and a refill rate of 10 tokens per second. It recorded 127 admissions and 773 rejections within the measured refill bounds. [Redis timing and response samples](rate-limit/token-bucket.json)

To repeat that benchmark, use a separate PowerShell session with the database settings loaded:

```powershell
$env:REDIS_URL = 'redis://127.0.0.1:56379/12'
$env:REDIS_RATE_LIMIT_ENABLED = 'true'
$env:REDIS_RATE_LIMIT_CAPACITY = '30'
$env:REDIS_RATE_LIMIT_REFILL_PER_SECOND = '10'
..venvScriptspython.exe -m experiments.benchmark_rate_limit --output experiments/results/local/rate-limit.json
```

For the separate host monitoring check, start the [host observability profile](../../docs/LOCAL_DEVELOPMENT.md#host-based-observability) and leave ports 8010–8011 and 9101–9105 free. Run `.\.venv\Scripts\python.exe -m experiments.verify_observability`. The probe verified seven scrape targets, one shared database snapshot and 16 Grafana panels.
