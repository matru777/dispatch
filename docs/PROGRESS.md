# Dispatch progress

## Checkpoint 0.1 — Workspace initialization

Completed 13 December 2026. The initially empty workspace is at `E:\Documents\dispatch`.

| Component | Verified status |
| --- | --- |
| Windows and shell | Windows 26H2, build `26300.10251`, 64-bit. Windows PowerShell `5.1.26100.10248`. |
| Python on PATH | CPython `3.12.7` (AMD64) at `C:\Users\OMEN\anaconda3\python.exe`. The `py` launcher and `python3` were unavailable on the checked PATH. |
| Additional Python | CPython `3.12.8` at `C:\Users\OMEN\AppData\Local\Programs\Python\Python312\python.exe`. |
| Git | `2.50.0.windows.1`. Repository initialized locally on `main`, with no commits. |
| Docker Desktop | Desktop `4.48.0` and CLI and Engine `28.5.1`. The running Linux engine answered on the `desktop-linux` context outside the sandbox. |
| Docker Compose | `docker compose` reports `v2.40.2-desktop.1` outside the sandbox. The standalone `docker-compose` executable reports `v2.40.0-desktop.1`. |
| WSL | WSL `2.6.1.0`, kernel `6.6.87.2-1`. Both `opp_env` (default) and `docker-desktop` were running as WSL 2 distributions when listed outside the sandbox. |

The sandbox denied access to Docker's user configuration and engine pipes and to WSL distribution enumeration. The read-only checks outside the sandbox verified Docker connectivity and WSL status. Git outside the sandbox flags `.git` as owned by `CodexSandboxOffline`. For read-only verification from the Windows account, use `git -c safe.directory=E:/Documents/dispatch status`. There are no blockers for this checkpoint.

Created `AGENTS.md` for project instructions, `README.md` for the overview and provisional stack, `.gitignore` for local artifacts, and this progress log. No dependencies or Docker images were downloaded, no services were started for this checkpoint, and no application code was added.

### Decisions left open at 0.1

- Define functional requirements and review system design in subsequent authorized checkpoints. Database schemas, API contracts, and detailed architecture remain open.
- Choose the project Python interpreter, environment location on `E:` where practical, and PostgreSQL version and local setup when implementation begins.

## Checkpoint 1.1 — PostgreSQL setup, schema, and seed data

Completed 14 December 2026. The initial functional and non-functional requirements discussion is complete. Capacity estimation is deferred until performance engineering.

- Created `.venv` under `E:\Documents\dispatch` using standalone CPython `3.12.8` (64-bit Windows). The existing `python` on `PATH` reports Anaconda `3.12.7`. Installed Psycopg and its binary wheel at `3.3.10` plus their required dependencies. `pip check` passed.
- Docker Desktop's Linux engine was initially unavailable. After launching Docker Desktop outside the sandbox, Docker Engine `28.5.1` and Compose `v2.40.2-desktop.1` started a healthy PostgreSQL `17.11` container on `127.0.0.1:55432`. Compose uses `postgres:17` and the named volume `dispatch_postgres_data` at `/var/lib/postgresql/data`.
- Created the `restaurants` and `menu_items` tables and inserted 10 fictional restaurants and 60 menu items, six per restaurant. A second setup run inserted zero rows. Setup matches fixtures by name, preserves existing rows, and commits schema and seed changes together. The schema file initializes tables and does not migrate existing definitions.
- Psycopg connected over TCP and returned restaurant and menu rows, including Monsoon Tiffin Room and Idli Sambar at 8,000 paise. Duplicate primary keys in both tables returned SQLSTATE `23505`, an orphan menu item returned `23503`, NULL restaurant name and menu price returned `23502`, and a negative price returned `23514`. A zero price was accepted and the probe rolled back.
- Restarted `dispatch-db-1` and verified the same container ID with a new start time. Before and after the restart, all stored fields produced the same SHA-256 fingerprint `c138ed7d9fee78cbe5f21d8536c474d693f549f46c219c945da19918c308968a` across 10 restaurants and 60 menu items. The database was left healthy.
- Local credentials are in the ignored `.env`; `.env.example` leaves the password blank. See the [README](../README.md) for the setup and verification commands.

API development and secondary indexes remain for later authorized checkpoints.

## Checkpoint 1.2 — Minimal FastAPI server and HTTP fundamentals

Completed 14 December 2026. Reused `.venv` with CPython `3.12.8` and pinned FastAPI `0.168.0` and Uvicorn `0.56.0` alongside Psycopg `3.3.10`. `pip check` passed. The synchronous `GET /health` handler runs independently of PostgreSQL.

Started Uvicorn from the project directory. The current entry point is `app.main:app`. Local HTTP requests returned the following results.

| Request | Observed response |
| --- | --- |
| `GET /health` | `200 OK`, `application/json`, `{"status":"ok"}` |
| `GET /nonexistent` | `404 Not Found`, `{"detail":"Not Found"}` |
| `POST /health` | `405 Method Not Allowed`, `Allow: GET`, `{"detail":"Method Not Allowed"}` |
| `GET /docs` | `200 OK`, `text/html`, Swagger UI page referencing `/openapi.json` |
| `GET /openapi.json` | `200 OK`, `application/json`, OpenAPI `3.1.0` with title `Dispatch` and `GET /health` |

Read-only Psycopg queries returned 10 restaurants and 60 menu items before Uvicorn started, while it was stopped, and after a new Uvicorn process started. All three snapshots matched the Checkpoint 1.1 fingerprint `c138ed7d9fee78cbe5f21d8536c474d693f549f46c219c945da19918c308968a`. A fresh `GET /health` returned `200 OK` after the restart.

The [README](../README.md) lists the manual PowerShell commands. The existing database scripts inherit `POSTGRES_DB`, `POSTGRES_USER`, and `POSTGRES_PASSWORD` from the calling PowerShell process after it imports the resolved Compose settings. The scripts read those values through `db.py`.

## Checkpoint 1.3 — Restaurant and menu retrieval

Completed 15 December 2026. Added synchronous `GET /restaurants`, `GET /restaurants/{restaurant_id}`, and `GET /restaurants/{restaurant_id}/menu` with Pydantic response models. Queries use the existing Psycopg connection, bind restaurant IDs as parameters, and order collections by ID. A single `LEFT JOIN` distinguishes a missing restaurant from an existing restaurant with an empty menu. Recorded the coding philosophy in `AGENTS.md` and declared the installed Pydantic `2.14.4` as a direct dependency. `pip check` passed.

Ran the restaurant integration suite (current module `tests.test_restaurants`) against Uvicorn on `127.0.0.1:8000` and PostgreSQL `17.11`. All eight tests passed. They covered health, ordered restaurant listing, restaurant details, ordered menu items and prices, both missing-restaurant `404` responses, an empty menu returning `200` and `[]`, and a non-integer ID returning `422`.

The existing `experiments/check_db.py` passed before and after the suite. Both runs found 10 restaurants and 60 menu items with the same row fingerprint `c138ed7d9fee78cbe5f21d8536c474d693f549f46c219c945da19918c308968a`. The empty-menu test cleaned up its temporary record. PostgreSQL remains running, and the Uvicorn test process was stopped. Collection responses currently return all matching rows.

## Checkpoint 1.4 — Synchronous connection pooling

Added `psycopg_pool` `3.3.4`. FastAPI's lifespan opens the pool, waits up to five seconds for two connections, and closes the pool at shutdown. Each worker has a maximum of ten connections. Restaurant queries use the pool's transaction context to commit on success, roll back on exceptions, and return the connection. An acquisition timeout returns HTTP `503` after five seconds. The setup and verification scripts retain direct connections. `httpx2` `2.18.1` supports the pool suite's FastAPI test client. `pip check` passed.

All eight restaurant tests passed against Uvicorn, and all three pool tests passed with PostgreSQL `17.11`.

| Pool check | Observed result |
| --- | --- |
| Startup, reuse, and shutdown | Startup opened backend PIDs `13525` and `13526`. Four subsequent checkouts used PID `13525`. Shutdown closed both PostgreSQL sessions and further checkout raised `PoolClosed`. |
| Concurrency and timeout | Ten requests held ten distinct PostgreSQL backends. Request eleven returned `503` after `5.05` seconds. After the lock was released, the ten requests returned `200` and all ten connections were available again. |
| Exception and commit | A real division-by-zero error rolled back the transaction and returned backend PID `13529`. The next checkout reused that PID, and a successful transaction committed its temporary-table write. |

`experiments/check_db.py` passed before and after the tests. Both runs found 10 restaurants and 60 menu items with fingerprint `c138ed7d9fee78cbe5f21d8536c474d693f549f46c219c945da19918c308968a`. PostgreSQL remains healthy. The verification Uvicorn process was stopped.

## Checkpoint 1.5 — Asynchronous database access and benchmarking

Captured the synchronous baseline before changing the application. The API now awaits Psycopg's `AsyncConnectionPool`, cursor operations, and connection cleanup. The pool still starts with two connections, grows to ten per worker, and waits up to five seconds for checkout. The SQL, API responses, and standalone synchronous connection path are preserved. [Psycopg pool documentation](https://www.psycopg.org/psycopg3/docs/api/pool.html)

Both runs used CPython 3.12.8, Uvicorn 0.56.0, one worker, the selector event loop, h11, disabled HTTP access logs, and the same Docker PostgreSQL 17.11 database. The local client cycled through `GET /restaurants`, `GET /restaurants/1`, and `GET /restaurants/1/menu` with one persistent HTTP connection per client. It made one 12-request-per-client warm-up and three measured trials at each concurrency. Each trial attempted 600, 600, 1,500, and 3,000 requests at concurrency 1, 10, 50, and 100, respectively.

Throughput is successful responses divided by total measured wall time. Median and nearest-rank p95 use individual successful latencies pooled across the three trials. Error rate includes non-200 responses and network errors across all measured attempts. The benchmark is closed-loop, with each client waiting for its last response before sending another request.

| Concurrency | Sync req/s | Async req/s | Sync median (ms) | Async median (ms) | Sync p95 (ms) | Async p95 (ms) | Errors sync / async |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 55.65 | 85.03 | 8.60 | 5.89 | 89.98 | 35.98 | 0.00% / 0.00% |
| 10 | 196.14 | 265.58 | 28.22 | 20.49 | 138.16 | 127.28 | 0.00% / 0.00% |
| 50 | 238.35 | 264.66 | 196.81 | 192.36 | 356.99 | 360.72 | 0.00% / 0.00% |
| 100 | 234.71 | 348.08 | 409.87 | 209.80 | 693.85 | 535.94 | 0.00% / 0.00% |

| Concurrency | Sync trial range (req/s) | Async trial range (req/s) |
| ---: | ---: | ---: |
| 1 | 48.13–73.45 | 60.00–165.35 |
| 10 | 170.31–218.65 | 262.80–267.50 |
| 50 | 200.46–271.99 | 223.37–369.60 |
| 100 | 226.01–246.67 | 311.18–371.40 |

Async had higher combined throughput at every measured level. At 50 clients its p95 rose by 3.73 ms. Some per-trial ranges overlap. These sequential before-and-after runs used one shared machine, a small seeded dataset, and a local client that competed with the server for resources. Results characterize this workload and do not establish production capacity.

All eight existing API tests passed against Uvicorn. The three existing pool scenarios and a new slow-query scenario passed against real PostgreSQL through FastAPI's test client. Startup established two backend sessions, repeated checkouts reused a PID, and both sessions closed after lifespan shutdown. A database exception rolled back, returned the same connection for reuse, and a later successful transaction committed. Ten concurrent requests reached PostgreSQL, the eleventh returned `503` after `5.01` seconds, and all ten connections returned to the pool. A menu query held by a PostgreSQL lock was still pending when restaurant detail and health completed in `0.016` seconds combined. The menu request returned `200` after the lock was released.

The standalone verification script passed before and after with 10 restaurants, 60 menu items, and fingerprint `c138ed7d9fee78cbe5f21d8536c474d693f549f46c219c945da19918c308968a`. `pip check` passed with the existing dependency versions. The benchmark server was stopped after verification.

## Checkpoint 2.1 — Core order placement

Added `customers`, `orders`, and `order_items`, plus three demonstration customers. The first setup run inserted three customers and zero restaurants or menu items. The second run inserted zero rows and returned the same customer records. The demo IDs were `1` (Anjali Rao), `2` (Kabir Shah), and `3` (Meera Nair).

Added `POST /orders`, `GET /orders/{order_id}`, and `GET /customers/{customer_id}/orders`. The API validates order inputs, calculates the integer-paise total from PostgreSQL menu prices, and stores each unit price on the order item. A single pooled transaction validates the order and writes the `PLACED` header and all items. Shared row locks hold restaurant state, item availability, and prices steady until commit. [PostgreSQL row-level locking](https://www.postgresql.org/docs/17/explicit-locking.html#LOCKING-ROWS)

All 22 integration tests passed against PostgreSQL 17.11. The eight restaurant and health tests ran against Uvicorn. The four pool tests and ten order tests used FastAPI's test client with the real database.

| Check | Observed result |
| --- | --- |
| Creation and retrieval | `POST` returned `201` with `PLACED`, a 40,000-paise server total, and two items. Detail matched the create response. Customer listings were scoped by ID and returned `[]` for an existing customer without orders. |
| Historical prices | Updating a fixture's menu price raised the next order's total to 55,000 paise. The earlier order still returned 40,000 paise and the original unit prices. |
| Validation and constraints | The API rejected missing records, closed restaurants, unavailable or mismatched items, empty orders, duplicates, and invalid quantities. Direct database probes rejected duplicate lines, missing references, zero quantity, and negative unit price. |
| Atomic rollback | A temporary PostgreSQL constraint rejected the second item insert. A separate connection found zero order headers and zero items for the failed request. Placement succeeded after the constraint was removed. |

`experiments/check_db.py` passed before setup and after the tests. The 10 restaurant rows and 60 menu rows retained fingerprint `c138ed7d9fee78cbe5f21d8536c474d693f549f46c219c945da19918c308968a`. Test fixtures were cleaned up, leaving the three demonstration customers and zero orders or order items. `pip check` passed. Authentication and authorization are pending, and repeating a successful `POST` creates another order.

## Checkpoint 2.2 — Authentication and authorization deferred

Authentication and authorization are deferred to a later stage because the developer has already implemented authentication in another project. Continue using demonstration customer IDs temporarily.

Keep Dispatch local-only until authentication and authorization are in place. Bind the API to `127.0.0.1` and avoid public deployments, proxies, or tunnels that expose it.

In later checkpoints, keep customer identity resolution at the HTTP boundary and pass the customer ID explicitly into business logic. When authentication is added, derive the acting customer ID from the authenticated identity and authorize access to customer resources before performing the operation.

## Checkpoint 2.3 — Inventory management and concurrent ordering

Added non-negative, non-null integer stock to `menu_items` and exposed it in menu responses. Running setup on the existing database initialized all 60 demo items to 20 units. Repeating setup and running the full test suite preserved those counts and all existing demonstration records.

Placement uses conditional `UPDATE ... RETURNING` statements to deduct stock and capture the unit price in ascending menu-item ID order. PostgreSQL serializes writes to the same row and rechecks the condition after a competing commit. The updates take write locks directly. Deductions, order creation, and item inserts share one transaction, so a shortage or database error rolls back the entire order. [PostgreSQL transaction isolation](https://www.postgresql.org/docs/17/transaction-iso.html#XACT-READ-COMMITTED) · [PostgreSQL row locks](https://www.postgresql.org/docs/17/explicit-locking.html#LOCKING-ROWS)

All 27 integration tests passed. In each of three 100-request trials, 10 orders committed and 90 requests returned an inventory `409`, with zero overselling and zero units left on the target item. In three 40-request overlapping trials with reversed payload order, 7 orders committed and 33 were rejected each time, leaving stock of 5 and 0. Exact-stock purchase, insufficient stock, unavailable items, negative stock rejection, and rollback after a forced order-line insert failure all passed. No unexpected failures occurred in the concurrency trials. [Methodology and recorded timings](../experiments/results/checkpoint_2.3/README.md)

Authentication remains deferred and development stays local-only.

## Checkpoint 2.4 — Order lifecycle and concurrent state transitions

Added `PATCH /orders/{order_id}/status` and `GET /orders/{order_id}/history`. The state machine advances `PLACED → ACCEPTED → PREPARING → READY → OUT_FOR_DELIVERY → DELIVERED` and permits cancellation from `PLACED` or `ACCEPTED`. A status patch requires the caller’s `expected_status`. PostgreSQL checks that predicate in the same statement that writes the new state. The losing request receives `409` after the competing update commits. Missing orders return `404`. [PostgreSQL transaction isolation](https://www.postgresql.org/docs/17/transaction-iso.html#XACT-READ-COMMITTED)

Added database status checks and a timestamped history table. Placement records the initial `PLACED` event using the order creation timestamp. Setup backfilled a pre-migration test order with one event and preserved it on repeat. Cancellation moves the order to a terminal state, restores stock in ascending menu-item ID order, and inserts its history event in one transaction.

All 34 integration tests passed. In each of three lock-controlled acceptance-versus-cancellation trials, one request succeeded and the other returned `409`. In three double-cancellation trials, one request restored stock from `[18, 17]` to `[20, 20]` and appended one `CANCELLED` event. The forced history-insert failure rolled back the status and both stock updates. The original data fingerprints and 1,200 units of demo stock matched after cleanup. [Concurrency results and methodology](../experiments/results/checkpoint_2.4/README.md)

Authentication and authorization remain deferred. Dispatch stays local-only.

## Checkpoint 2.5 — Cart and simulated payments

Added persistent one-restaurant carts, with live menu pricing and stock reserved at checkout. Cart edits and checkout lock the same persistent row for each customer. Successful checkout runs the existing order writer with the cart transaction’s cursor, so the inventory deductions, order and items, initial history, simulated payment, and cart clearing commit together. A simulated decline records an attempt with no linked order and returns `402`, preserving the cart and inventory. [PostgreSQL row locks](https://www.postgresql.org/docs/17/explicit-locking.html#LOCKING-ROWS)

Paid cancellation records the full simulated refund against the original payment in the same transaction as cancellation, stock restoration, and history. The existing conditional order-status update admits one cancelling transaction, and the refund primary key allows one refund per payment. Existing unpaid orders can still cancel and restore stock.

All 46 integration tests passed, including the 34 existing tests. In three trials each, concurrent first adds created one cart, concurrent edits kept both additions, and checkout racing an add preserved the purchased and retained quantities. Two concurrent checkouts always produced one order, one payment, and one empty-cart `409`. Two paid cancellations always produced one refund and one `409`. A late cart-clear failure rolled back checkout, and a forced history failure during paid cancellation rolled back both the refund and stock restoration. Setup and test cleanup preserved the existing rows and all 1,200 demo stock units. [Concurrency results and methodology](../experiments/results/checkpoint_2.5/README.md)

Payment outcomes are caller-selected simulations. Checkout protects the current cart contents. A later checkout can buy newly added contents. Authentication remains deferred and Dispatch stays local-only.

## Checkpoint 3.1 — Redis infrastructure and fundamentals

Added a separate `redis:8-alpine` Compose service. Host port `6379` was occupied, so the service publishes `127.0.0.1:56379` and keeps port `6379` inside its container. Redis persistence is disabled for local development. The observed server version was `8.12.2`. Added redis-py `8.2.1` and the `REDIS_URL` setting in `.env.example` and the ignored local `.env`. [Redis official image](https://hub.docker.com/_/redis)

FastAPI’s lifespan creates one async Redis client and its pool per worker and stores it at `app.state.redis_client`. The connect and command timeouts default to one second each. A failed startup probe logs a warning and PostgreSQL-backed requests continue. Shutdown closes the client and its pool. Business endpoints continue to use PostgreSQL directly. [redis-py async example](https://redis.readthedocs.io/en/stable/examples/asyncio_examples.html)

`experiments/check_redis.py` verified `PING`, `SET`, `GET`, `EXISTS`, `EXPIRE`, `TTL`, `INCR`, and `DEL` against the live server. JSON decoded back to the original object. The expiring key’s `TTL` returned `-1`, then `2`, then `-2` once it expired, and `GET` returned `None`. `INCR` returned `1` and `2`, and `DEL` removed the counter. All sequential commands reused Redis connection `60`. An independent `CLIENT LIST` check confirmed it disappeared when the app lifespan closed. [Redis TTL command](https://redis.io/docs/latest/commands/ttl/)

Stopped the Dispatch Redis container and observed a connection timeout on Windows. The app logged that Redis was unavailable and completed startup. All 46 regression tests passed while Redis was stopped, including eight over Uvicorn in 0.163 seconds and 38 pool, order, lifecycle, and cart tests in 49.117 seconds. All ten PostgreSQL table snapshots matched, including 60 menu items with 1,200 units of stock. The PostgreSQL container ID and start time matched, and `pip check` passed. Redis was then restarted and both Compose services were healthy.

## Checkpoint 3.2 — Cache-aside restaurant reads

Added cache-aside to the restaurant list, detail, and menu endpoints using the existing PostgreSQL queries and response schemas. Pydantic serializes and validates cached JSON, including timestamp fields. Redis stores the value and TTL together with `SET EX`. The default is 60 seconds via `REDIS_CACHE_TTL_SECONDS`. The helper records hits, misses, and failures. A failed Redis read falls back to PostgreSQL without attempting a second Redis operation for that request. A failed cache write preserves the successful read response. PostgreSQL errors propagate normally. [Redis SET command](https://redis.io/docs/latest/commands/set/)

Seven cache tests and four focused pool regressions passed with Redis running in 7.969 seconds. The pool fixture bypasses caching so the lock tests always exercise PostgreSQL. All three cached routes produced byte-identical uncached, cold, and warm responses. Each cold request called PostgreSQL once and each warm request skipped that call. A two-second TTL expired and repopulated with observed `TTL` values of `2`, `-2`, and `2`. A forced `SET` error still returned HTTP `200`. Tests also verified recovery from invalid JSON, that missing restaurants remain uncached, and that a successful empty menu can be cached.

Stopped Redis and reran all 46 existing tests. The eight Uvicorn requests in the restaurant and health suite passed in 6.249 seconds, and the other 38 tests passed in 50.262 seconds. Real Redis read timeouts were logged for all three cached routes, which continued to return PostgreSQL responses. All ten PostgreSQL table snapshots matched before and after verification, including 1,200 units of demo stock. PostgreSQL did not restart, Redis was restored, and both services were healthy at the end.

Menu stock displayed to clients can be stale until the configured TTL expires. Inventory validation, order placement, checkout, and payments continue to use PostgreSQL directly. Cache invalidation is planned for Checkpoint 3.3.

## Checkpoint 3.3 — Cache consistency and invalidation

Direct placement, paid checkout, and cancellation await the PostgreSQL operation before deleting `dispatch:restaurants:{restaurant_id}:menu`. The pooled transaction has committed when the database function returns, so Redis stays outside the transaction. Only that menu key is deleted. A Redis deletion error is logged and the API returns the committed result. The existing TTL remains the fallback. [Redis DEL command](https://redis.io/docs/latest/commands/del/)

| Verification | Observed result |
| --- | --- |
| Direct order | The affected key was removed and the next menu request repopulated stock from `[20, 20]` to `[18, 17]`. The restaurant list, affected restaurant detail, and another restaurant’s menu entries were unchanged. |
| Paid cart checkout | Cart edits kept the cached menu intact. Successful checkout removed the key and the next read showed `[18, 17]`. |
| Cancellation | Acceptance kept the populated menu intact. Cancellation removed the key and the next read showed restored stock `[20, 20]`. |
| Rollbacks and decline | Forced order-item insert errors during direct placement and checkout, a decline, and a forced cancellation history-insert error left their menu keys and PostgreSQL stock unchanged. |
| Failed Redis deletion | A separate PostgreSQL connection saw `[18, 17]` during the `DEL` probe. The order still returned `201`, while a warm menu read returned `[20, 20]`. The test observed `TTL` values `3 → -2 → 3`, with the first post-expiry read returning `[18, 17]`. |

All 59 integration tests passed with Redis running, including the 46 existing integration tests, seven cache-aside tests, and six new invalidation tests. Eight Uvicorn tests took 0.457 seconds, and the other 51 took 29.611 seconds. `pip check` passed. PostgreSQL kept the same container ID and startup time. Both Compose services were healthy afterward.

The read-only snapshots below matched before and after the suite, including 1,200 total stock units.

| PostgreSQL tables | Rows | SHA-256 of ordered rows, before and after |
| --- | ---: | --- |
| `customers` | 3 | `5ee4dc50d0200d9ddc7b7fac3d2dd81ac3e05e5760b7b782fa751227f8425d9f` |
| `restaurants` | 10 | `6f69dead239a56efbe57e2ad56f9a2216a0e416341a1047a3900bb1a85983596` |
| `menu_items` | 60 | `5228cb5a4a9ad8e2f86739a6e87c17469240b53c7ac4f74e0b7a1a67da48d44a` |
| `orders`, `order_items`, `order_status_history`, `carts`, `cart_items`, `payments`, `payment_refunds` | 0 each | `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945` each |

Menu reads are eventually consistent. A concurrent miss can fetch old stock before commit and store it after the writer deletes the key. That late population can keep old stock visible for a full TTL measured from the cache write. Existing stale entries can also survive until expiry if deletion fails or is interrupted after commit. PostgreSQL remains authoritative for inventory, orders, and payments. [Cache-aside consistency](https://learn.microsoft.com/en-us/azure/architecture/patterns/cache-aside)

## Checkpoint 3.4A — Distributed cache stampede protection

Confirmed the recorded Checkpoint 3.3 verification before measuring the baseline. The existing cache helper now acquires a per-key five-second Redis lease with `SET NX PX` and a unique 20-byte token. The owner rechecks the cache, loads and populates on a miss, and releases with atomic `DELEX … IFEQ`. Waiters poll asynchronously every 50 ms for up to two seconds. Requests fall back to PostgreSQL on failure or wait expiry. The coordinated write still uses the configured cache TTL. [Redis distributed locking guidance](https://redis.io/docs/latest/develop/clients/patterns/distributed-locks/)

The unchanged benchmark drove three cold bursts of 100 concurrent menu requests per variant. The baseline made 300 real PostgreSQL retrievals and the protected path made three. Combined throughput was 91.79 versus 91.78 requests per second. Median latency was 685.96 versus 754.01 ms, and p95 was 1136.58 versus 1182.10 ms. Both variants had zero errors. These observations describe the local workload with a 250 ms injected delay. [Methodology, per-trial results, and raw samples](../experiments/results/checkpoint_3.4a/README.md)

All 59 existing tests and eight new lock tests passed. The new tests used independent Redis clients to verify coordination, different keys making progress together, expiry and ownership-safe replacement, loader failure, wait-budget fallback, and a real unreachable socket. The lock suite passed again after its async fixture cleanup was corrected. PostgreSQL snapshots matched across all ten tables and total demo stock remained 1,200. Both Compose services were healthy afterward.

A loader can outlive its lease and finish while a new owner is fetching. Requests that exceed the wait budget can also fetch independently. Lease ownership prevents the old owner from deleting a replacement lock. It does not fence cache population or synchronize with order invalidation, so a concurrent reader can still repopulate stale data after a write. The configured cache TTL bounds the lifetime of that entry from its late cache write. PostgreSQL remains authoritative for inventory and payments.

## Checkpoints 3.4B and 3.4C — Negative caching and TTL jitter

Restaurant detail and menu reads now store a distinct marker for confirmed absence, with a configurable 10-second default TTL. The existing lock path coordinates positive and negative fills. Marker hits preserve `404`, empty menus stay `200` with `[]`, and a loader exception leaves the response cache key unwritten. Successful values use a configurable random offset of ±10 seconds around the 60-second default. A jitter setting of zero gives deterministic expiration, and the positive TTL is clamped to at least one second. Negative entries use their independent TTL.

Each 20-request sequential missing-detail and missing-menu probe went from 20 PostgreSQL retrievals before the change to one afterward, with every response still returning `404`. The concurrent run returned 48 `404` responses with one retrieval per key. After a three-second negative entry expired, the new restaurant and its empty menu returned `200`. Redis reported 19 distinct TTL values from 50 through 70 seconds across 40 positive entries, and the negative entry reported a TTL of 10 seconds. [Verification methodology, counts, and TTL histogram](../experiments/results/checkpoint_3.4bc/README.md)

All 71 tests passed, including the 67 existing tests and four new ones. The existing nonexistent-restaurant case now asserts negative caching. The eight Uvicorn tests also passed with Redis stopped, and the invalidation suite passed after Redis was restored. All ten PostgreSQL table snapshots matched, with 1,200 units of demo stock. Both Compose services were healthy afterward.

The short negative TTL limits how long a cached absence can hide newly created data. Jitter spreads positive expirations so fewer keys tend to become cold together. The per-key lease still coordinates readers of one cold key, and earlier consistency limits continue to apply.

## Repository organization and readability refactor

Saved the pre-refactor source, tests, and historical results in local Git commit `474c60f`. Moved FastAPI startup to `app/main.py`, routes to `app/api/`, SQL and transactions to `app/services/`, shared connections and caching to `app/core/`, and Pydantic models to `app/schemas/`. Moved setup and schema to `database/`, integration tests to `tests/`, and benchmarks and probes to `experiments/`. The [codebase guide](CODEBASE_GUIDE.md) traces the main request flows, and [AGENTS.md](../AGENTS.md) records the continuing readability and commenting guidelines.

Order placement and checkout still share `insert_order()`. The service now names the per-item deduction and stock restoration steps explicitly. The transaction owners, row-lock order, and post-commit cache invalidation points remain in the same execution paths. Cache comments mark the lookup, expiring lease, recheck, load, write, and release steps.

| Verification | Observed result |
| --- | --- |
| Pre-refactor baseline | All 71 tests passed, including eight loopback HTTP tests in 0.394 s and 63 in-process integration tests in 43.039 s. |
| Root-level discovery | All 71 tests passed in 43.122 s using `python -m unittest discover -s tests -t .` with Uvicorn serving the HTTP subset. Test edits were limited to imports, mock targets, and setup guidance. |
| HTTP and lifecycle | `/health`, `/docs`, and `/openapi.json` returned `200`. The parsed OpenAPI document matched the baseline across all 14 operations. The PostgreSQL pool lifecycle test confirmed both startup connections closed. The Redis probe confirmed that its pooled connection closed at shutdown. |
| Redis outage and recovery | All eight HTTP tests passed with Redis down at startup (6.324 s) and when Redis stopped after startup (6.838 s). The same running app logged a warm cache hit after Redis restarted. |
| PostgreSQL | Ordered row hashes across all ten tables matched the pre-refactor snapshot. The database held 3 customers, 10 restaurants, 60 menu items, and 1,200 stock units. Order, cart, and payment tables remained empty after fixture cleanup. The schema file matched the Git checkpoint, and the standalone constraint probe passed. |
| Experiments | The relocated HTTP benchmark completed 17,100 measured requests with zero errors. The relocated stampede benchmark completed three 100-request measured bursts with one real PostgreSQL retrieval and zero errors per burst. These smoke runs verified the commands with the current application and cache settings. |
| Artifacts and dependencies | Both historical stampede JSON files matched their Git checkpoint contents after Git line-ending normalization. Historical reports retain their measurements under `experiments/results/`. `pip check` passed. |

Authentication remains deferred, and Dispatch stays local-only. These smoke runs provide execution checks on the current stack. The historical benchmark results describe their respective checkpoints and workloads. Use the [root-level commands](../README.md) to reproduce the checks.
