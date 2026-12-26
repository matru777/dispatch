# Dispatch codebase guide

Start with [`app/main.py`](../app/main.py). `lifespan()` waits for PostgreSQL, probes optional Redis, and closes both pools on shutdown. The file also defines `/health`, shared exception handlers, and router registration. Then choose a route in `app/api/` and trace its call into `app/services/`. Payload and response models live in `app/schemas/`. [`database/schema.sql`](../database/schema.sql) shows the constraints that back the services. Tests use the local PostgreSQL and Redis instances, and only `tests/test_restaurants.py` needs a separately running Uvicorn server.

## Frontend integration

The [React application](../frontend/src/main.tsx) routes roles to their own workspace after login. [The session provider](../frontend/src/session.tsx) keeps the demo token in the current tab, and [the API client](../frontend/src/api.ts) adds the bearer header, translates backend errors and retains pending checkout keys. FastAPI remains responsible for enforcing permissions and state transitions.

[The workspace routes](../app/api/workspaces.py) provide the three role-scoped reads needed by the frontend. The restaurant route derives the restaurant ID from the account. The rider route selects their active assignment. Operations lists recent orders for admins. The [query](../app/services/workspaces.py) keeps item prices, partner information and pickup coordinates in one read.

[Customer tracking](../frontend/src/tracking.tsx) reads a snapshot, obtains the order cookie and connects through Vite. The [proxy](../frontend/vite.config.ts) maps the cookie to the browser-visible order path. The client rejects older location versions and reconnects to fetch the current snapshot. The rider simulator in [workspaces.tsx](../frontend/src/workspaces.tsx) sends real location requests and stops when the delivery ends or the view unmounts. [Frontend setup](../frontend/README.md)

## Authentication and authorization

1. [The account migration](../database/0060_user_accounts.sql) links customer, restaurant and rider accounts to their existing records. `ADMIN` accounts have no record link. [The local provisioning command](../app/provision_account.py) writes a password hash and the chosen role after prompting at a trusted terminal. The public registration transaction in [the account service](../app/services/accounts.py) always creates a customer.
2. Follow `login()` in [the authentication routes](../app/api/authentication.py). Redis limits attempts before Argon2id runs, and an unknown account still performs a password check against a dummy hash. [The auth core](../app/core/auth.py) signs an expiring token. [The API startup](../app/main.py) checks for the signing configuration and the `user_accounts` table.
3. [The auth dependencies](../app/api/auth_dependencies.py) validate the JWT and load the current role and business record from PostgreSQL. The [cart](../app/api/carts.py) and [order](../app/api/orders.py) routes pass the authenticated customer ID into the service, including the idempotency scope. The order route checks ownership and the permitted target status before calling the existing state machine. The [courier routes](../app/api/delivery_partners.py) use the linked rider ID. Workers continue to call service functions without HTTP credentials.
4. [Tracking](../app/api/delivery_tracking.py) uses a separate token audience and an order-scoped cookie. The API bearer token authorizes session issuance. The socket rechecks order ownership and origin before starting the subscription. [Setup, permissions and token limits](LOCAL_DEVELOPMENT.md#authentication-and-local-provisioning)

## Observability

1. [HTTP instrumentation](../app/core/observability.py) wraps request handling and rate limiting. It creates a request ID, tags metrics with the matched route template, and uses a fixed `unmatched` label when routing did not run. Successful writes and error responses have structured logs. Successful reads are covered by metrics without a per-read log.
2. [The scrape endpoint](../app/api/metrics.py) requires a separate bearer token. It exports process-local metrics and PostgreSQL pool statistics. Only the configured API instance collects durable outbox and assignment job totals. The scrape has a short database budget and reports snapshot failure independently.
3. [The outbox relay](../app/core/outbox.py) counts a publish or scheduled retry after its database write commits. The [Kafka worker](../app/workers/order_event_worker.py) counts record outcomes after offset commit and samples lag using the broker end offset. The [assignment service](../app/services/delivery_assignments.py) measures successful attempts after commit, while [the job worker](../app/workers/delivery_assignment_worker.py) records durable retry decisions.
4. [Tracking](../app/api/delivery_tracking.py) counts accepted sockets until both tasks are cleaned up. Redis cache and tracking failures have bounded operation labels. Request, order, and event IDs can appear in structured logs, and none of them are metric labels. [Startup and dashboard](LOCAL_DEVELOPMENT.md#local-observability)

## Restaurant browsing

1. [`app/api/restaurants.py`](../app/api/restaurants.py) handles the three reads in `list_restaurants()`, `get_restaurant()`, and `get_menu()`. Each passes a namespaced key, a Pydantic adapter, and a loader to `get_or_load()`.
2. On a cache miss that needs a database read, the loader calls the matching function in [`app/services/restaurants.py`](../app/services/restaurants.py). The service borrows a pooled connection and returns rows in ascending ID order. The menu query uses a left join to distinguish a missing restaurant from an empty menu.
3. The route maps `None` to `404` on detail and menu reads. FastAPI serializes successful data using the models in [`app/schemas/restaurants.py`](../app/schemas/restaurants.py).

## Delivery partners

1. [`app/api/delivery_partners.py`](../app/api/delivery_partners.py) defines the registration, read, availability, and location routes. [`app/schemas/delivery_partners.py`](../app/schemas/delivery_partners.py) limits client availability input to `AVAILABLE` and `OFFLINE`. Responses also represent `BUSY`.
2. Read `set_availability()` in [`app/services/delivery_partners.py`](../app/services/delivery_partners.py). `SELECT … FOR UPDATE` holds the partner row lock from the status check through the write. If a writer commits `BUSY` first, a waiting availability request sees it and returns `409`. Availability requests that target an allowed state can be repeated.
3. `update_location()` replaces the two coordinates and database timestamp in one `UPDATE … RETURNING`. The [migration](../database/0051_delivery_partners.sql) enforces coordinate ranges and keeps each point complete. A partner's location and timestamp start unset, and the restaurant columns stay nullable until coordinates are supplied. [API examples](LOCAL_DEVELOPMENT.md#delivery-partners) · [Integration tests](../tests/test_delivery_partners.py)

## Delivery assignment

1. Start at `update_location()` in [the partner service](../app/services/delivery_partners.py). PostgreSQL increments `location_version` in the same row update as the point and timestamp. [The HTTP route](../app/api/delivery_partners.py) calls [the Redis index writer](../app/core/delivery_geo.py) after commit. Compare the serialized decimal versions in the Lua script, then trace the one-shot [reconciliation command](../app/workers/rebuild_delivery_geo.py), which reuses that writer.
2. Follow `assign_order()` in [the assignment service](../app/services/delivery_assignments.py). Redis `GEOSEARCH` returns all indexed IDs in each radius, sorted by distance. Taking every ID lets PostgreSQL reject nearby ineligible partners without hiding candidates farther down the Redis result. The SQL uses Haversine distance from the current database coordinates and filters against database time. The fallback runs the same query without Redis IDs.
3. Read `assign_candidate()` in that service. It locks the order, checks `READY` and uniqueness, then takes a partner row lock with `FOR UPDATE SKIP LOCKED` inside the eligibility query. Creating the assignment and setting `BUSY` commit together. The [migration](../database/0052_delivery_assignments.sql) adds a unique order key and a partial unique index on partners with active assignments.
4. [The order service](../app/services/orders.py) already locks the order on status updates. On `DELIVERED` it calls `complete_assignment()` before appending history or the optional outbox event. The status, completion timestamp, and partner release all commit together. [API examples](LOCAL_DEVELOPMENT.md#delivery-assignment) · [Integration tests](../tests/test_delivery_assignments.py)

## Automatic delivery assignment

1. Trace the existing `READY` transition from [the order service](../app/services/orders.py) through the [outbox relay](../app/workers/outbox_relay.py). The new role in [the order-event worker](../app/workers/order_event_worker.py) uses the same topic, validation, offset commits, retry, and DLQ paths.
2. Read [`apply_order_event()`](../app/services/order_event_consumers.py) next to [`enqueue_ready_order()`](../app/services/delivery_assignment_jobs.py). The processed-event key and unique order job commit together. The consumer rechecks the locked order and safely ignores a replay for an order that moved on.
3. [The assignment worker](../app/workers/delivery_assignment_worker.py) calls `claim_job()` to take one due row. While `PROCESSING`, `next_attempt_at` is the lease deadline. After lease expiry another worker can replace the token. The [migration](../database/0053_delivery_assignment_jobs.sql) limits the due index to active jobs.
4. Follow `assign_order()` and `assign_candidate()` in [the shared assignment service](../app/services/delivery_assignments.py). Redis discovery runs outside the claim transaction. The write locks the order, checks the current token for an automatic request, claims the partner, and completes the job with the assignment insert. A failed attempt with temporary unavailability schedules a later job retry. A stale claim cannot commit an assignment or reschedule a newer claim.

## Live delivery tracking

1. Follow the location PATCH through [the partner service](../app/services/delivery_partners.py) and [its route](../app/api/delivery_partners.py). The service resolves the active assignment while holding the partner row lock. The HTTP handler writes Redis GEO and sends an order-specific signal only after PostgreSQL commits. [The order status route](../app/api/orders.py) signals the transition out for delivery or completion.
2. [Tracking routes](../app/api/delivery_tracking.py) check the local boundary and the authenticated customer's ownership before an HTTP read or WebSocket subscription. [The PostgreSQL snapshot](../app/services/delivery_tracking.py) joins the order to its active assignment and then its assigned partner. A stale Redis signal cannot supply another partner's coordinates.
3. [The Pub/Sub helper](../app/core/tracking_pubsub.py) waits for a subscription acknowledgment before the first database read. A notification queued during that read triggers another snapshot. `stream_tracking()` compares the version and the rest of the snapshot to suppress older or repeated values while allowing a status-only update. Periodic reads cover missed notifications and Redis outages.
4. The socket handler runs a sender beside a disconnect listener. The first to finish cancels the other and releases the subscription. Sending has a deadline. Delivery completion ends the stream even when its Pub/Sub signal is lost. [Protocol and startup](LOCAL_DEVELOPMENT.md#live-delivery-tracking) · [Integration tests](../tests/test_delivery_tracking.py)

## Rate limiting

1. [`app/main.py`](../app/main.py) registers `rate_limit_request()` as HTTP middleware. At startup it loads the opt-in configuration with `rate_limit_settings()` and sets up the shared Redis client.
2. [`app/core/rate_limit.py`](../app/core/rate_limit.py) skips checks for exempt endpoints and calls `consume_token()` for the connection IP. The Lua script reads Redis time and updates the bucket in one atomic operation.
3. The middleware returns `429` and `Retry-After` on rejection. Admitted requests continue to the router, so even a warm restaurant cache hit consumes a token. Redis errors are logged and the request continues.

## Cart modification

1. [`app/api/carts.py`](../app/api/carts.py) handles `get_cart()`, `add_cart_item()`, `update_cart_item()`, and `remove_cart_item()`. [`app/schemas/carts.py`](../app/schemas/carts.py) and [`app/schemas/orders.py`](../app/schemas/orders.py) validate payloads and responses.
2. [`app/services/carts.py`](../app/services/carts.py) takes the write through `add_item()`, `update_quantity()`, or `remove_item()`. Each calls `lock_cart()` to ensure a persistent customer cart row exists and acquire its `FOR UPDATE` lock. The add path enforces one restaurant per cart, and removal clears the restaurant when the cart becomes empty.
3. `read_cart()` calculates the cart total from live menu prices. The write and its resulting cart read share one transaction. `get_cart()` calls `read_cart()` directly. Inventory is deducted during order creation.

## Checkout

1. [`app/api/carts.py`](../app/api/carts.py) calls `checkout()` in [`app/services/carts.py`](../app/services/carts.py). It locks the cart through `lock_cart()`, then calls `read_cart()` to see the contents after any earlier edit or checkout.
2. For a simulated success, `checkout()` calls `insert_order()` in [`app/services/orders.py`](../app/services/orders.py) using the same cursor. After inventory deductions, order items, and initial history are written, `checkout()` inserts the payment and clears the cart. The service exits the connection context and commits before returning to the route.
3. The route calls `invalidate_menu()` in [`app/core/cache.py`](../app/core/cache.py) after a purchase. A simulated decline records the declined payment, preserves cart contents, and returns `402`. An exception rolls back the transaction.

## Direct order placement

1. [`app/api/orders.py`](../app/api/orders.py) validates the request through `OrderCreate` in [`app/schemas/orders.py`](../app/schemas/orders.py). Its `place_order()` handler calls `place_order()` in [`app/services/orders.py`](../app/services/orders.py).
2. The service borrows a connection and calls `insert_order()`. It validates the customer and restaurant, then calls `deduct_menu_item()` in ascending menu-item ID order. Each conditional update checks availability and stock and returns the unit price to save on the order item.
3. `insert_order()` records the order, items, and initial `PLACED` event. All writes commit together, or roll back together on error. The route invalidates the affected menu via `invalidate_menu()` after commit.

## API idempotency

1. [Order](../app/api/orders.py) and [checkout](../app/api/carts.py) routes validate the optional header and derive the customer from the authenticated account. Their services call [`reserve_or_replay()`](../app/core/idempotency.py) before locking inventory or the cart. Customer, operation, and key form the [primary key](../database/0045_api_idempotency.sql). The SHA-256 fingerprint covers normalized client inputs within that scope.
2. Compare `INSERT … ON CONFLICT DO NOTHING` with the following `SELECT`. Under PostgreSQL's default Read Committed isolation, a concurrent insert can wait for the first transaction. After a commit, the next statement sees the winner's response. After a rollback, a waiting request can acquire the key and do the work.
3. Follow `save_response()` inside [direct placement](../app/services/orders.py) and [checkout](../app/services/carts.py). The reservation, stock, order, optional payment and outbox, and response snapshot commit together. A replay returns the saved status and body before reaching business writes or cache invalidation. Checkout reserves the key using the requested payment outcome, before reading current cart contents.

## Cancellation

1. [`app/api/orders.py`](../app/api/orders.py) handles `update_order_status()` and calls `transition_order()` in [`app/services/orders.py`](../app/services/orders.py).
2. `transition_order()` checks the state machine and applies a conditional update against the expected status. The winning cancellation calls `restore_inventory()` in ascending menu-item ID order, inserts a refund if a payment exists, and appends the cancellation history event in the same transaction.
3. After commit, `update_order_status()` calls `invalidate_menu()`. `get_order_history()` in the same route and service modules returns the stored events in recording order.

## Redis cache population

1. [`app/core/cache.py`](../app/core/cache.py) starts in `get_or_load()` and calls `read_cached()`. A valid cached result or confirmed-absence marker can satisfy the route immediately.
2. On a miss, `get_or_load()` acquires a per-key expiring lease with `SET NX PX`. Waiters poll Redis and can fall back to PostgreSQL if the wait budget expires or Redis fails. The owner calls `read_cached()` again before invoking the PostgreSQL loader supplied by the route.
3. `get_or_load()` validates and serializes the result, then writes it with an atomic TTL. Positive entries use jitter and confirmed absences use a fixed TTL. `release_lock()` uses `DELEX … IFEQ` to release only the matching lease. A loader error propagates and the lease is released in `finally`.

## Standalone Kafka demo

1. [`compose.yaml`](../compose.yaml) starts a combined KRaft broker and controller. The [local setup commands](LOCAL_DEVELOPMENT.md#local-kafka-demo) create `dispatch.demo.events` with one partition. The experiment uses its own [optional requirements](../requirements-kafka.txt).
2. [`experiments/kafka_producer.py`](../experiments/kafka_producer.py) opens an asynchronous producer. `publish_events()` encodes fictional events as JSON bytes, sets the order ID as the record key, and calls `send_and_wait()` to receive a partition and offset from Kafka.
3. [`experiments/kafka_consumer.py`](../experiments/kafka_consumer.py) opens a separate consumer. `consume_events()` assigns partition `0`, seeks to the requested offset, decodes the JSON, and prints the records with their Kafka coordinates. It can read records after the producer process has exited because Kafka stores them in its log.
4. Each script closes its client in a `finally` block and uses separate work and cleanup deadlines. The application lifecycle and order workflows stay in `app/`.

## Order events and worker offsets

Runtime worker entry points live in `app/workers/`. The standalone Kafka demo and verification scripts remain in `experiments/`. See the [worker commands](LOCAL_DEVELOPMENT.md#order-events-and-workers).

1. [`app/main.py`](../app/main.py) reads the enqueue flag on startup. The [order service](../app/services/orders.py) and [cart service](../app/services/carts.py) pass their existing transaction cursor to the outbox. The business writes and the `outbox_events` insert commit together. [Migration](../database/0043_outbox_events.sql) · [Event schema](../app/schemas/order_events.py)
2. [`app/core/outbox.py`](../app/core/outbox.py) builds the event on enqueue and claims the earliest eligible event for an order at relay time. Search for `FOR UPDATE OF pending SKIP LOCKED` and the earlier-event predicate to see how concurrent relays divide work.
3. [`app/workers/outbox_relay.py`](../app/workers/outbox_relay.py) runs the polling loop and owns the [idempotent Kafka producer](../app/core/order_events.py). A successful acknowledgment lets the relay mark the row published. A send failure sets the next retry time and keeps the same stored JSON and event ID.
4. [`app/workers/order_event_worker.py`](../app/workers/order_event_worker.py) validates one record and calls [`apply_order_event()`](../app/services/order_event_consumers.py). Read the registration and business write together. Their shared transaction makes a replay safe even when an earlier worker died after PostgreSQL commit.
5. Follow `handle_record()` to see transient retry, the partition assignment check, and the explicit `offset + 1` commit. An invalid record takes the dead-letter path and needs a Kafka acknowledgment before the source commit. [Consumer migration](../database/0044_consumer_processing.sql) · [Reliability notes](LOCAL_DEVELOPMENT.md#reliability-and-ordering) · [Group behavior check](../experiments/verify_order_events.py)

## Container startup and request routing

1. [The backend Dockerfile](../Dockerfile) installs the pinned requirements in a cached layer and copies the application and migrations. [The frontend Dockerfile](../frontend/Dockerfile) runs the Vite production build in Node and copies the generated static files into Nginx. The two build allowlists exclude local environment files, credentials, tests and experiment data.
2. [The runtime Compose overlay](../compose.runtime.yaml) removes the database, Redis and Kafka host port bindings. The `migrate` and `kafka-topics` jobs finish before API and worker startup. Both APIs and the five runtime workers reuse the backend image. Follow [database settings](../app/core/db.py) to see how service DNS and ports replace the Windows defaults.
3. [Nginx routing](../frontend/nginx/dispatch.conf.template) serves `index.html` on client-side routes, forwards `/api/` to the two replicas, and preserves WebSocket upgrades. Check `X-Dispatch-Upstream` to see the selected replica. Nginx watches Docker DNS so replacement container addresses can be discovered. A single replica uses the same configuration.
4. Nginx replaces the client forwarding headers. Uvicorn accepts them only from the reserved proxy address. Follow [the tracking route](../app/api/delivery_tracking.py) for the loopback, origin and ownership checks. Nginx adds `/api` to the tracking cookie path. Both APIs validate tokens with the same key and Redis Pub/Sub bridges live updates from one API to a WebSocket on the other.
5. [Prometheus targets](../observability/prometheus.runtime.yml) use internal service names and a private scrape token. The primary API alone enables the [shared backlog snapshot](../app/api/metrics.py). The [CI workflow](../.github/workflows/checks.yml) initializes clean infrastructure on a GitHub runner, performs a Kafka smoke test, runs regressions and builds both images. [Container startup and maintenance](../README.md#containerized-dispatch)

The README covers [local setup](LOCAL_DEVELOPMENT.md#local-postgresql), [tests](LOCAL_DEVELOPMENT.md#integration-tests), and [benchmarks](LOCAL_DEVELOPMENT.md#benchmark). For past observations, see [project progress](PROGRESS.md) and the [recorded experiments](../experiments/results/).
