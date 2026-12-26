# Phase 7 performance and scrape verification

The client, Uvicorn, and Docker Desktop ran on one Windows 11 laptop with an Intel Core i7-14650HX (16 cores, 24 logical threads), 15.71 GiB of usable RAM, and Python 3.12.8. PostgreSQL, Redis and Kafka were local Compose services. The workloads are short, single-machine experiments. They do not measure production capacity or isolate instrumentation overhead.

## Reproduce

Use the project virtual environment with the PostgreSQL settings loaded and the local services started. The experiments create disposable PostgreSQL databases and use isolated experiment resources. To avoid replacing this record, choose fresh output filenames.

```powershell
.\.venv\Scripts\python.exe -m experiments.benchmark_phase7 --seconds 5 --concurrency 12 --output experiments/results/phase7-http-local.json
.\.venv\Scripts\python.exe -m experiments.verify_delivery_assignment_pipeline experiments/results/phase7-assignment-local.json
.\.venv\Scripts\python.exe -m experiments.verify_delivery_tracking experiments/results/phase7-tracking-local.json
.\.venv\Scripts\python.exe -m experiments.verify_observability
```

The last command requires the optional [observability stack](../../../README.md#local-observability) and free host ports `8010–8011` and `9101–9105`. It started two API and five worker processes, confirmed all seven Prometheus targets were up, saw nine Kafka partition-lag series and exactly one database snapshot, and queried the provisioned Grafana datasource. The **Dispatch Overview** dashboard contained sixteen panels.

## HTTP workloads

Twelve asynchronous clients alternated restaurant detail and menu requests with persistent loopback connections. The warmed Redis and intentionally uncached paths each ran for about five seconds using one Uvicorn process. The burst issued 60 concurrent order placements against an item with 12 units, using an authenticated customer and unique idempotency keys. Times run from client request to response. Throughput counts all responses. p95 and p99 use nearest rank.

| Workload | Requests | Requests/s | Median ms | p95 ms | p99 ms | Unexpected error rate |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Warm Redis reads | 6,610 | 1,320.42 | 8.92 | 10.46 | 12.44 | 0% |
| Uncached reads | 5,309 | 1,060.47 | 11.00 | 13.11 | 20.09 | 0% |
| Order burst | 60 | 245.49 | 202.23 | 235.07 | 237.95 | 0% |

The burst produced 12 successful orders, 48 expected inventory conflicts, and zero remaining units. The raw HTTP error rate for the burst was 80% because conflicts are 4xx responses. With an unreachable Redis endpoint, a menu read returned `200`, order placement with an existing JWT returned `201`, and password login failed closed with `503`. [Raw HTTP samples](http.json)

## Assignment and tracking workloads

The authenticated restaurant transitions went through the real transactional outbox, Kafka broker, consumer, and two assignment-worker loops. Assignment latency is database `assigned_at` minus the READY history timestamp. Throughput uses the elapsed client-side phase and includes observation of committed assignments. There were 34 distinct active assignments across setup, timed, and recovery phases. During Kafka unavailability the API committed READY and kept its event in the outbox. When the broker was reachable again, assignment completed. A crashed claim also recovered on attempt two after a temporary disposable-database connection failure.

Tracking used two Uvicorn processes, authenticated rider PATCH requests, and two scoped customer WebSocket sessions. After 10 warm-ups, latency was measured from each PATCH start to receipt and decoding on the remote socket. Throughput covers the 50-update phase, including the local subscriber. A separate process with unreachable Redis accepted a location and delivered it through PostgreSQL polling, and delivery completion left zero Redis subscribers.

| Workload | Samples | Completions/s | Median ms | p95 ms | p99 ms | Unexpected error rate |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Sequential READY to assignment | 7 | 2.02 | 437.55 | 472.68 | 472.68 | 0% |
| Concurrent READY to assignment | 24 | 35.41 | 427.71 | 488.16 | 498.66 | 0% |
| PATCH to remote WebSocket | 50 | 79.16 | 10.74 | 15.35 | 85.95 | 0% |

Nearest-rank tail values in the smaller samples can be the maximum. The samples describe this particular laptop run and include worker polling and connection scheduling. [Raw assignment samples](assignment.json) · [Raw tracking samples](tracking.json)
