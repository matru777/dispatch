# Architecture

Dispatch is a FastAPI modular monolith with separate worker processes. React uses the same authenticated API for all four workspaces. [The system diagram](../README.md#system-architecture) shows the local Compose topology.

## Request routing and trust

[Nginx](../frontend/nginx/dispatch.conf.template) serves the SPA, strips `/api` for upstream requests, upgrades WebSockets, and rewrites the tracking cookie path for the browser. The balanced profile adds a second FastAPI instance. Both use the same signing key. Uvicorn trusts forwarded addresses only from the reserved proxy IP, and Nginx replaces incoming forwarding headers. Tracking additionally checks the local connection, same origin, order ownership, and the order-scoped session.

Passwords are hashed with Argon2id. The API derives roles and account IDs from signed, expiring JWTs and verifies resource ownership server-side. The frontend route guards only shape navigation. [Authentication and provisioning](LOCAL_DEVELOPMENT.md#authentication-and-local-provisioning)

## Checkout and inventory

1. The [cart service](../app/services/carts.py) takes a row lock on the cart and reads current prices. It calls the [order service](../app/services/orders.py) to conditionally decrement stock in menu-item ID order. The unit price is stored with the order item.
2. Order, items, payment, initial status history, cart clearing, and any outbox event share the same transaction. A failure rolls back the corresponding writes. Cancellation uses a conditional status transition, so inventory restoration and any refund happen once.
3. [Idempotency](../app/core/idempotency.py) scopes each optional key by customer and operation. A unique reservation serializes competing attempts. The successful response commits with the order, and a changed fingerprint returns a conflict.

PostgreSQL waits for competing row updates and rechecks the stock predicate before applying a deduction. Acquiring menu-item locks in the same order avoids the common two-item lock cycle. Redis catalog values can be stale, so the order transaction uses database prices and inventory.

## Outbox and consumer recovery

The [outbox relay](../app/workers/outbox_relay.py) claims the oldest eligible unpublished event per order with `FOR UPDATE SKIP LOCKED`. It uses the order ID as the Kafka key, marks rows after broker acknowledgment, and retries with backoff. A Kafka outage leaves events durably queued. A crash after acknowledgment can resend the same event ID. Kafka orders appends within a partition.

The [consumers](../app/workers/order_event_worker.py) use separate groups for notifications, analytics, and assignment. Each [processing transaction](../app/services/order_event_consumers.py) registers the event ID with its consumer name and applies the corresponding effect. Offsets advance after commit or detection of a previously applied event. Transient errors retry. Invalid records go to the dead-letter topic, which can receive duplicates after a crash or replay.

## Assignment and tracking

1. The assignment consumer stages a [durable PostgreSQL job](../app/services/delivery_assignment_jobs.py) for a READY order. The [assignment worker](../app/workers/delivery_assignment_worker.py) claims it with an expiring lease and searches Redis GEO within 5, 10, and 15 km.
2. The [assignment service](../app/services/delivery_assignments.py) checks distance, location freshness and rider availability in PostgreSQL. It falls back to a database search when Redis yields no usable candidate. Final row locks, lease checks, and unique constraints protect concurrent assignments. Delivery releases the rider in the same transaction as the status change.
3. After a committed location PATCH, Redis GEO accepts only a location version at least as recent as the indexed version. A reconciliation command can rebuild entries from PostgreSQL. An order-specific Pub/Sub signal prompts the [WebSocket subscriber](../app/api/delivery_tracking.py) to read the latest location from PostgreSQL. The signal carries no coordinates. A reconnect starts from a fresh snapshot. Periodic reads cover lost signals, and delivery ends the stream.

## Redis cache and rate limits

Restaurant reads use [cache-aside](../app/core/cache.py) with separate positive and negative TTLs, positive TTL jitter, and short per-key leases. Inventory writes invalidate the corresponding menu after commit. A read already loading from PostgreSQL can repopulate stale data, bounded by TTL. Checkout and assignment still validate against PostgreSQL.

The [optional token bucket](../app/core/rate_limit.py) uses Redis time and a Lua script so replicas share a single atomic budget per client IP. The general limiter fails open if Redis is unavailable. Password endpoints use their own throttling and fail closed.

## Observability

Structured logs include request IDs and relevant worker identifiers. [Prometheus](../observability/prometheus.runtime.yml) scrapes API and worker metrics separately. Only the primary API collects shared PostgreSQL backlog counts. Grafana reads the provisioned Prometheus datasource. [Local setup](LOCAL_DEVELOPMENT.md#local-observability)
