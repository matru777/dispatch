# Dispatch

Dispatch is an event-driven food delivery backend with a React interface for customers, restaurants, riders, and admins. Checkout commits inventory and order events together in PostgreSQL. Kafka drives background dispatch, while Redis GEO finds nearby riders and Redis Pub/Sub carries tracking signals across API replicas.

## Screenshots

| Customer | Live delivery tracking |
| --- | --- |
| [![Restaurant browsing](frontend/docs/screenshots/customer.png)](frontend/docs/screenshots/customer.png) | [![Order tracking map](frontend/docs/screenshots/tracking.png)](frontend/docs/screenshots/tracking.png) |

[![Dispatch Grafana dashboard](docs/grafana-dashboard.png)](docs/grafana-dashboard.png)

[Restaurant, rider, and admin screens](frontend/README.md#screenshots)

## System architecture

```mermaid
flowchart LR
    subgraph request["HTTP and WebSocket requests"]
        direction TB
        Browser["React browser app"] --> Edge["Nginx"]
        Edge --> API["FastAPI · 1 or 2 replicas"]
        API --> PG[("PostgreSQL<br/>Source of truth")]
        API <--> Redis[("Redis<br/>Cache, GEO, rate limits, Pub/Sub")]
    end

    subgraph events["Asynchronous event processing"]
        direction TB
        Outbox["PostgreSQL outbox"] --> Relay["Outbox relay"]
        Relay --> Kafka["Kafka"]
        Kafka --> Effects["Notification and analytics consumers"]
        Kafka --> Ready["Delivery assignment consumer"]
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

The outbox and job queue share the business database. The assignment worker uses Redis to find candidates and PostgreSQL to reserve a rider. The Compose stack runs on one machine.

## Key engineering decisions

| Problem | Approach |
| --- | --- |
| Concurrent checkout | Conditional stock updates and row locks prevent overselling. The idempotency response and outbox event commit with the order. |
| Event recovery | The relay retries unpublished rows. Consumers deduplicate database effects before advancing Kafka offsets. |
| Rider assignment | Redis GEO narrows the search. PostgreSQL rechecks eligibility and enforces one active assignment per rider. Expiring job leases allow recovery after a worker stops. |
| Live tracking | Redis signals the order’s WebSocket subscribers. They read the latest authorized location from PostgreSQL and poll after missed updates. |

[Execution flows, caching, security, and operational trade-offs](docs/ARCHITECTURE.md)

## Performance and reliability

These are local measurements on one laptop with disposable data.

| Workload | Observed result |
| --- | --- |
| Restaurant and menu reads, 12 clients | Warm Redis reached **1,320 req/s** at **10.46 ms p95**. Uncached reads reached **1,060 req/s** at **13.11 ms p95**. |
| Inventory contention | 100 requests for 10 units produced **10 orders, 90 conflicts, and zero overselling**. |
| Delivery assignment | **34 active assignments** used 34 distinct riders, including recovery cases. |
| Cross-instance tracking | **15.35 ms p95** from rider PATCH to remote WebSocket over 50 measured updates. |

[Read and tracking methodology](experiments/results/phase_7/README.md) · [Inventory contention](experiments/results/checkpoint_2.3/README.md) · [Assignment recovery](experiments/results/checkpoint_5.3/README.md) · [Runtime failure checks](experiments/results/checkpoint_8.2/README.md)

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
