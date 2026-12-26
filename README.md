# Dispatch

Dispatch takes a food order from menu browsing and checkout through restaurant preparation, automatic rider assignment, and live delivery tracking. The backend protects inventory during concurrent checkout, recovers background work after outages, and keeps customers up to date across API replicas.

FastAPI and PostgreSQL handle business state. Kafka carries committed events to background consumers, while Redis supports cached reads, dispatch, and live tracking. A React frontend exercises the same authenticated APIs.

## Features and user roles

| Role | Workflow |
| --- | --- |
| Customer | Browse menus, check out, and track an order. |
| Restaurant | Accept orders and advance them through preparation and pickup readiness. |
| Rider | Manage availability, confirm pickup, report location, and complete delivery. |
| Admin | View orders and rider availability and assign a rider manually. |

| Customer | Live delivery tracking |
| --- | --- |
| [![Restaurant browsing](frontend/docs/screenshots/customer.png)](frontend/docs/screenshots/customer.png) | [![Order tracking map](frontend/docs/screenshots/tracking.png)](frontend/docs/screenshots/tracking.png) |

[Restaurant, rider, and admin screens](frontend/README.md#screenshots)

## System architecture

```mermaid
flowchart LR
    subgraph request["HTTP and WebSocket requests"]
        direction TB
        Browser["React browser app"] -->|"HTTP and WebSocket"| Edge["Nginx"]
        Edge --> API["FastAPI · 1 or 2 replicas"]
        API --> PG[("PostgreSQL<br/>Source of truth")]
        API <--> Redis[("Redis<br/>Cache, GEO, rate limits, Pub/Sub")]
    end

    subgraph events["Asynchronous event processing"]
        direction TB
        Outbox["PostgreSQL outbox"] --> Relay["Outbox relay"]
        Relay --> Kafka["Kafka"]
        Kafka --> Effects["Notification and analytics groups"]
        Kafka --> Ready["Assignment consumer group"]
        Ready --> Jobs["Durable jobs in PostgreSQL"]
        Jobs --> Worker["Assignment worker"]
    end

    subgraph monitoring["Observability"]
        direction TB
        Grafana --> Prometheus
        Prometheus -->|scrapes| Targets["APIs and workers"]
    end

    request -->|"Order event in PostgreSQL"| events
```

Nginx serves the React build and routes API requests and WebSockets to FastAPI. The outbox and job queue share the business database. A location write on one replica can signal a WebSocket on the other through Redis Pub/Sub. The Compose stack runs on one machine.

## Engineering highlights

- **Concurrency and order consistency.** Checkout locks the cart and conditionally deducts stock in item ID order. Order, payment, and outbox writes commit together. A customer-scoped idempotency key saves the successful response in the same transaction, preventing a retry from placing a second order.
- **Distributed caching and rate limiting.** Restaurant reads use Redis cache-aside, post-commit menu invalidation, and TTL jitter. Short per-key leases coalesce cold reads, reducing simultaneous PostgreSQL queries. An optional Lua token bucket shares one budget per client IP across replicas.
- **Reliable event processing.** The transactional outbox preserves events during broker outages. The relay retries publishing, and consumers deduplicate database effects before advancing offsets. Transient failures retry and malformed events go to a dead-letter topic.
- **Automatic delivery assignment.** READY orders enqueue durable jobs with expiring leases so another worker can reclaim interrupted work. Redis GEO narrows the search and PostgreSQL rechecks eligibility and enforces one active assignment per rider. Location versions protect the index from late writes, and reconciliation can rebuild it.
- **Real-time delivery tracking.** Redis Pub/Sub signals updates to order-scoped WebSockets. Each socket reads the latest authorized position from PostgreSQL. Periodic polling and a fresh snapshot on reconnect cover missed signals.
- **Security and infrastructure.** Argon2id hashes passwords, and expiring JWTs identify accounts whose roles and resource ownership are checked server-side. Docker Compose runs the APIs and workers as separate processes. Request IDs correlate logs, Prometheus scrapes process metrics, and Grafana visualizes them. GitHub Actions runs regressions and builds both images.

[Execution flows and design trade-offs](docs/ARCHITECTURE.md)

## Performance and reliability

These are local measurements on one laptop with disposable data.

| Workload | Observed result |
| --- | --- |
| Restaurant and menu reads, 12 clients | Warm Redis reached **1,320 req/s** at **10.46 ms p95**. Uncached reads reached **1,060 req/s** at **13.11 ms p95**. |
| Inventory contention | 100 requests for 10 units produced **10 orders, 90 conflicts, and zero overselling**. |
| Delivery assignment | **34 active assignments** used 34 distinct riders, including recovery cases. |
| Cross-instance tracking | **15.35 ms p95** from rider PATCH to remote WebSocket over 50 measured updates. |

[Workloads, reproduction commands, and raw measurements](experiments/results/README.md)

## Technology stack

Python, FastAPI, Psycopg, PostgreSQL, Redis, Kafka, React, TypeScript, Vite, Leaflet, Docker Compose, Nginx, Prometheus, and Grafana.

<a id="containerized-dispatch"></a>

## Quick start

Install Docker Engine 28+ and Docker Compose 2.24.4+. [Create the local runtime environment file](docs/LOCAL_DEVELOPMENT.md#docker-runtime), then run:

```sh
docker compose -p dispatch-local --env-file .env.runtime -f compose.yaml -f compose.runtime.yaml --profile kafka up --build -d --wait --wait-timeout 120
```

Open [Dispatch](http://127.0.0.1:8080) or the [API docs](http://127.0.0.1:8080/api/docs). Compose applies migrations, seeds the catalog, and creates Kafka topics. Add `--profile balanced` before `up` for a second API replica. [Demo accounts and shutdown](docs/LOCAL_DEVELOPMENT.md#demo-accounts)

<a id="local-observability"></a>

[Optional Prometheus and Grafana setup](docs/LOCAL_DEVELOPMENT.md#local-observability)

## Testing

[GitHub Actions](https://github.com/matru777/dispatch/actions) runs backend regressions, frontend lint, type checks and unit tests, and both image builds. Use the [local test instructions](docs/LOCAL_DEVELOPMENT.md#integration-tests) or the [browser delivery test](frontend/README.md#tests-and-disposable-browser-demo) to exercise the stack with disposable data.

## Repository structure

```text
app/            API, services, and workers
database/       Schema, migrations, and seeds
frontend/       React app, Nginx, and browser tests
tests/          Backend regression tests
experiments/    Benchmarks, failure probes, and results
observability/  Prometheus and Grafana configuration
docs/           Architecture and local development
```

## Limitations

The stack uses one PostgreSQL server and one Kafka broker. Event delivery is at least once, and Pub/Sub messages can be lost. Payments and rider GPS movement are simulated. Access tokens expire without server-side logout revocation. Tracking and monitoring are loopback-only, and cloud deployment is pending.
