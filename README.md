# Dispatch — Event-Driven Food Delivery Platform

Dispatch runs restaurant discovery, ordering, and delivery through four authenticated interfaces for customers, restaurants, riders, and admins. The backend is an asynchronous FastAPI modular monolith with standalone Kafka and delivery workers. The React frontend exercises the same authenticated APIs used by the integration tests.

The main engineering problems are keeping inventory and assignments correct under concurrent writes, publishing events reliably after database changes, and streaming a rider’s latest location across API replicas.

## Application screenshots

| Customer | Restaurant |
| --- | --- |
| [![Customer workspace](frontend/docs/screenshots/customer.png)](frontend/docs/screenshots/customer.png) | [![Restaurant order queue](frontend/docs/screenshots/restaurant.png)](frontend/docs/screenshots/restaurant.png) |

| Delivery partner | Admin |
| --- | --- |
| [![Mobile rider workspace](frontend/docs/screenshots/rider.png)](frontend/docs/screenshots/rider.png) | [![Admin operations workspace](frontend/docs/screenshots/admin.png)](frontend/docs/screenshots/admin.png) |

[![Customer live delivery tracking](frontend/docs/screenshots/tracking.png)](frontend/docs/screenshots/tracking.png)

The screenshots were captured during browser verification with fictional accounts and coordinates.

[![Grafana Dispatch Overview during a disposable workload](docs/grafana-dashboard.png)](docs/grafana-dashboard.png)

## System architecture

```mermaid
flowchart LR
    Browser["React browser app"] -->|"HTTP /api and WebSocket"| Gateway["Nginx: static files + load balancer"]
    Gateway --> API1["FastAPI 1"]
    Gateway --> API2["FastAPI 2"]
    API1 & API2 --> PG[("PostgreSQL")]
    API1 & API2 <-->|"Cache, GEO, rate limits, tracking Pub/Sub"| Redis[("Redis")]
    PG -->|"Outbox rows"| Relay["Transactional outbox relay"]
    Relay --> Kafka[("Kafka")]
    Kafka --> N["Notification consumer"]
    Kafka --> A["Analytics consumer"]
    Kafka --> C["Delivery assignment consumer"]
    N & A & C --> PG
    PG -->|"Durable assignment jobs"| Worker["Assignment jobs worker"]
    Worker -->|"GEO discovery"| Redis
    Worker -->|"Commit assignment"| PG
    Prom["Prometheus"] -. "Process metrics" .-> API1 & API2 & Relay & N & A & C & Worker
    Graf["Grafana"] --> Prom
```

Both API replicas and all workers run as separate processes in one local Compose project. PostgreSQL and Kafka each run on a single node.

## Engineering decisions

| Area | Implementation |
| --- | --- |
| Concurrency | PostgreSQL row locks and conditional inventory updates serialize competing writes. A partial unique index protects the one-active-assignment-per-rider invariant. Idempotency keys reserve and store a successful response inside the order transaction. |
| Caching | Restaurant and menu reads use Redis cache-aside with post-commit invalidation, negative caching, TTL jitter, and short per-key leases for stampede protection. PostgreSQL remains authoritative for inventory. |
| Rate limiting | A Redis Lua script updates one token bucket per client IP using Redis time. Nginx overwrites client-provided forwarding headers and Uvicorn trusts only the proxy. |
| Event delivery | An outbox relay publishes order-keyed events to Kafka. Independent consumer groups commit their database effects and event registration before committing offsets. Retries handle transient failures, and malformed records go to a dead-letter topic. |
| Dispatch and tracking | Redis GEO finds candidates. PostgreSQL verifies eligibility, freshness, and actual distance. Monotonic location versions protect the index from reordered writes, and reconciliation can rebuild it. Redis Pub/Sub signals active sockets to read the latest authorized snapshot. |
| Security and operations | Argon2id hashes passwords. Signed, expiring JWTs and ownership checks protect business routes. Structured logs carry request IDs. Prometheus and Grafana observe both APIs and the workers. GitHub Actions checks regressions and image builds after publication. |

## Execution flows

1. **Checkout.** The service locks the cart, deducts stock in menu-item order, and records the order, payment, history, and outbox event in one transaction. A successful commit clears the cart. A replay with the original idempotency key returns the saved response.
2. **Outbox to consumer.** The relay uses `FOR UPDATE SKIP LOCKED` to claim rows and marks them published after Kafka acknowledges. Each consumer registers the event and applies its database change atomically. Replay after an offset-commit failure can safely recognize the event.
3. **Automatic assignment.** A READY event schedules a PostgreSQL job before the Kafka offset advances. A worker claims the job with a lease, discovers candidates, then revalidates the claim, order, and rider at commit. Exhausted candidates trigger backoff. An expired lease allows another worker to resume.
4. **Live tracking.** The rider’s PATCH commits a new location version and signals the order’s Redis channel. A WebSocket on either replica checks the scoped session cookie and ownership, then sends a snapshot followed by versioned updates. Reads from PostgreSQL cover missed signals, and delivery completion closes the stream.

[Read the code in execution order](docs/CODEBASE_GUIDE.md).

## Performance and reliability

| Read workload | Requests/s | Median | p95 |
| --- | ---: | ---: | ---: |
| Warm Redis | 1,320.42 | 8.92 ms | 10.46 ms |
| Uncached | 1,060.47 | 11.00 ms | 13.11 ms |

Warm reads had **24.5% higher throughput** and **20.2% lower p95 latency** in this run. Twelve asynchronous clients alternated restaurant and menu reads over persistent loopback connections, about five seconds per path, on one Uvicorn process. Both paths had zero unexpected errors. The client, app, and Docker Desktop shared a Windows 11 laptop with an Intel Core i7-14650HX and 15.71 GiB usable RAM. [Methodology and raw samples](experiments/results/phase_7/README.md)

| Verification | Observed result |
| --- | --- |
| Inventory contention | 100 concurrent requests for 10 units yielded 10 orders, 90 inventory conflicts, and zero overselling. [Inventory experiment](experiments/results/checkpoint_2.3/README.md) |
| Assignment and recovery | 34 active assignments had 34 distinct partners. A crashed worker claim recovered on its second attempt. [Assignment experiment](experiments/results/checkpoint_5.3/README.md) |
| Kafka outage and replay | An order committed with Kafka down and its outbox event published after recovery. A consumer replay after database commit produced no duplicate business effect. [Outage test](experiments/results/checkpoint_8.2/README.md) · [Replay experiment](experiments/results/checkpoint_4.4/README.md) |
| Replica coordination | One four-token bucket admitted 4 of 12 requests across both replicas. Eight identical idempotent requests produced one order and one outbox row. [Container runtime checks](experiments/results/checkpoint_8.2/README.md) |
| Tracking | Across 50 rider updates after 10 warm-ups, PATCH-to-remote-WebSocket latency was 10.74 ms median and 15.35 ms p95. [Tracking methodology](experiments/results/phase_7/README.md#assignment-and-tracking-workloads) |
| Regression | 151 backend tests passed on Windows and in the Linux image. Three frontend unit tests passed. Chrome completed checkout through delivery on the packaged stack across all four roles. [Checkpoint results](docs/PROGRESS.md#checkpoint-82--containerized-runtime-nginx-and-ci) |

These measurements characterize short local workloads with disposable data.

## Stack

| Responsibility | Tools |
| --- | --- |
| API and background workers | Python 3.12, FastAPI, Uvicorn, Psycopg 3, Pydantic |
| Durable storage and cache | PostgreSQL 17, Redis 8 |
| Event streaming | Apache Kafka in KRaft mode, aiokafka |
| Browser application | React, TypeScript, Vite, Tailwind CSS, Leaflet, OpenStreetMap |
| Runtime and metrics | Docker Compose, Nginx, Prometheus, Grafana |
| Verification | unittest, Vitest, Playwright, GitHub Actions |

## Containerized Dispatch

Use Docker Engine 28+, Docker Compose 2.24.4+, and PowerShell. Python 3.12 is useful for generating secrets and running the host tests.

Copy [`.env.example`](.env.example) to `.env.runtime`. Set `POSTGRES_DB=dispatch_demo` for a disposable demo and set unique values for `POSTGRES_PASSWORD` and `AUTH_JWT_SECRET`. Generate each with `py -3.12 -c "import secrets; print(secrets.token_urlsafe(32))"`. The file is ignored by Git. For an interactive demo, set `DELIVERY_LOCATION_FRESHNESS_SECONDS=300` to leave time for the restaurant workflow.

```powershell
$runtime = @('-p', 'dispatch-runtime', '--env-file', '.env.runtime', '-f', 'compose.yaml', '-f', 'compose.runtime.yaml', '--profile', 'kafka', '--profile', 'balanced')
docker compose @runtime build migrate frontend
docker compose @runtime up -d --wait --wait-timeout 120
docker compose @runtime ps -a
```

Open [Dispatch](http://127.0.0.1:8080) and [API documentation](http://127.0.0.1:8080/api/docs). Omit `--profile balanced` for a fresh single-API project. The Compose startup jobs run migrations, seed the catalog, and create the order and dead-letter topics before starting dependent services.

To generate the disposable role accounts and seed a nearby rider and restaurant, use the dedicated database with empty account and order tables:

```powershell
Get-Content frontend/e2e/demo_data.py -Raw |
    docker compose @runtime exec -T -e DISPATCH_DEMO_DB=dispatch_demo api python -
```

The command prints disposable passwords locally. Sign in using separate browser profiles. Place an order at **Tamarind & Co.**, mark it READY in the kitchen, then use the rider workspace for pickup, GPS simulation, and delivery. For other accounts, see [local provisioning](docs/LOCAL_DEVELOPMENT.md#authentication-and-local-provisioning).

### Local observability

Create the private token and Grafana password files following the [observability setup](docs/LOCAL_DEVELOPMENT.md#local-observability). Then enable the profile:

```powershell
$env:DISPATCH_METRICS_TOKEN = (Get-Content .observability-token -Raw).Trim()
$observability = $runtime + @('--profile', 'observability')
docker compose @observability up -d --wait --wait-timeout 120
docker compose @observability logs --tail 50 api outbox assignment-jobs
```

See [Prometheus targets](http://127.0.0.1:59090/targets) and the [Dispatch Overview dashboard](http://127.0.0.1:53000/d/dispatch-overview/dispatch-overview). Grafana uses `admin` and the local `.observability-grafana-password` file. Stop the stack with `docker compose @observability stop`, or with `docker compose @runtime stop` when using only the base application. Both keep named volumes.

## Testing and benchmarks

- **Backend.** Start PostgreSQL and Redis, select a disposable database, apply migrations, and start a local Uvicorn instance for the live HTTP tests. Run `.\.venv\Scripts\python.exe -m unittest discover -s tests -t . -v`. [Prerequisites and test isolation](docs/LOCAL_DEVELOPMENT.md#integration-tests)
- **Frontend.** From `frontend/`, run `npm ci`, `npm run lint`, `npm run typecheck`, `npm test`, and `npm run build`.
- **Browser.** Run `npm run test:e2e` from `frontend/` with Chrome and the infrastructure available. The default fixture creates disposable accounts, a database, and broker resources. The container mode runs against the Nginx URL with disposable accounts. [Both browser modes](frontend/README.md#tests-and-disposable-browser-demo)
- **Experiments.** Start with the [Phase 7 methodology](experiments/results/phase_7/README.md) or [Compose recovery probes](experiments/results/checkpoint_8.2/README.md). Use fresh output filenames and disposable resources.

## Repository structure

```text
app/             HTTP routes, services, schemas, shared infrastructure, workers
database/        PostgreSQL migrations, seeds, and setup
frontend/        React app, Nginx configuration, and browser tests
observability/   Prometheus targets and Grafana provisioning
tests/           Backend integration and regression tests
experiments/     Benchmarks, failure probes, and recorded results
docs/            Codebase guide, host instructions, and checkpoint history
.github/         Continuous integration workflow
```

## Trade-offs and deployment status

- The local stack uses one PostgreSQL server and one Kafka broker. Two API replicas demonstrate cross-process coordination on one machine. Multi-machine failover is outside the verified setup.
- Events are delivered at least once. Transactional consumer deduplication protects the recorded database effects. An ambiguous acknowledgment can still produce a duplicate Kafka record.
- Payments are simulated. The GPS simulator sends synthetic points near the restaurant. Redis Pub/Sub is best effort, and reconnecting or polling retrieves the latest committed snapshot.
- Access tokens expire after 15 minutes by default. Logout discards the client token. There is no refresh or revocation flow. Tracking remains loopback-only.
- Local measurements cover small, repeatable workloads. Cloud deployment, public TLS, and operational secret storage remain pending.
