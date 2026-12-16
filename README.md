# Dispatch

Dispatch is a learning-first distributed food ordering and delivery platform. It will model the journey from restaurant discovery and ordering through preparation, delivery assignment, and live tracking. Early development will use fictional restaurants and menus, simulated participants, and simulated payments. Core functionality will require no commercial restaurant APIs or paid APIs.

The project builds practical backend engineering, CS fundamentals, system design, and distributed systems skills for SDE interviews. Implementation starts with a modular monolith and grows through small, testable checkpoints. Testing and basic logging begin with the first implementation checkpoint.

## Provisional stack

- **Current application** uses FastAPI, PostgreSQL, and parameterized SQL through Psycopg 3. The API uses an asynchronous PostgreSQL pool and optional Redis caching for restaurant reads.
- **Later checkpoints** add Redis-backed rate limiting and introduce Apache Kafka for event-driven processing after reviewing their trade-offs. Maps, road routing, and real-time tracking are planned for later phases.

## Repository layout

| Path | Responsibility |
| --- | --- |
| `app/main.py` | FastAPI entry point, connection lifespans, router registration, error handlers, and health check |
| `app/api/` | Restaurant, order, and cart HTTP handlers |
| `app/services/` | Restaurant queries, order and inventory transactions, cart edits, checkout, and simulated payments |
| `app/schemas/` | Pydantic request and response models by domain |
| `app/core/` | PostgreSQL configuration and direct connections, Redis client, and shared cache logic |
| `database/` | `schema.sql` and the `setup_db.py` setup and seed script |
| `tests/` | Integration tests and their local fixtures |
| `experiments/` | HTTP and cache stampede benchmarks, plus standalone PostgreSQL and Redis probes |
| `experiments/results/` | Historical benchmark methodology, measurements, and verification reports |
| `docs/` | Codebase navigation and checkpoint history |

Start at [app/main.py](app/main.py), then follow a route in `app/api/` into the corresponding service. The guide traces restaurant reads, cart edits, checkout, direct order placement, cancellation, and Redis population. [Codebase guide](docs/CODEBASE_GUIDE.md)

## Local HTTP server

Start PostgreSQL and load the database environment variables using the steps below. In that same PowerShell window, start Uvicorn with the virtual environment's Python.

```powershell
Set-Location -LiteralPath 'E:\Documents\dispatch'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --loop asyncio:SelectorEventLoop
```

Use the explicit selector loop on Windows because Psycopg's asynchronous connections require it. [Psycopg asynchronous operations](https://www.psycopg.org/psycopg3/docs/advanced/async.html#asynchronous-operations)

From another PowerShell window, run `curl.exe -i http://127.0.0.1:8000/restaurants`. Swagger UI is at `http://127.0.0.1:8000/docs`. Use `Ctrl+C` in the server window to stop Uvicorn.

| Route | Response |
| --- | --- |
| `GET /health` | `200` and `{"status":"ok"}` once the app is running |
| `GET /restaurants` | Restaurants in ascending ID order |
| `GET /restaurants/{restaurant_id}` | One restaurant, or `404` if it does not exist |
| `GET /restaurants/{restaurant_id}/menu` | Menu items with current `stock` in ascending ID order, `[]` for an empty menu, or `404` for a missing restaurant |
| `POST /orders` | `201` with the placed order and its items |
| `GET /orders/{order_id}` | Order details and items, or `404` for a missing order |
| `PATCH /orders/{order_id}/status` | `200` with the updated order summary, `409` for an invalid or stale transition, or `404` for a missing order |
| `GET /orders/{order_id}/history` | Status events with timestamps in recording order, or `404` for a missing order |
| `GET /customers/{customer_id}/orders` | Order summaries in descending ID order, `[]` for a customer without orders, or `404` for a missing customer |
| `GET /customers/{customer_id}/cart` | Current cart, including live prices and total in paise |
| `POST /customers/{customer_id}/cart/items` | Adds the requested quantity and returns the cart |
| `PATCH /customers/{customer_id}/cart/items/{menu_item_id}` | Replaces the quantity and returns the cart |
| `DELETE /customers/{customer_id}/cart/items/{menu_item_id}` | Removes the item and returns the cart |
| `POST /customers/{customer_id}/cart/checkout` | `201` with the order and simulated payment, `402` for a simulated decline, or `409` for an empty cart or an order conflict |

Menu prices are integers in paise. Collections currently return all matching rows.

At startup, FastAPI waits up to five seconds for the pool's two initial database connections. Each Uvicorn worker can grow its pool to ten connections and closes it at shutdown. Database-backed routes return `503` with `{"detail":"Database connection unavailable"}` if no connection becomes available within five seconds. `/health` remains a liveness check and performs no database query. The setup and verification scripts continue to use direct connections. [Psycopg pool documentation](https://www.psycopg.org/psycopg3/docs/api/pool.html)

## Local PostgreSQL

From the project directory in PowerShell, copy `.env.example` to `.env` if needed and set a strong local `POSTGRES_PASSWORD`. Keep `.env` private. The database listens on `127.0.0.1:55432` and stores its data in a Docker named volume. Use the existing `.venv` if present.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
docker compose up -d --wait db

$databaseSettings = (docker compose config --format json | ConvertFrom-Json).services.db.environment
foreach ($setting in $databaseSettings.PSObject.Properties) {
    [Environment]::SetEnvironmentVariable($setting.Name, [string]$setting.Value, 'Process')
}
.\.venv\Scripts\python.exe -m database.setup_db
.\.venv\Scripts\python.exe -m experiments.check_db
```

Compose resolves `POSTGRES_DB`, `POSTGRES_USER`, and `POSTGRES_PASSWORD` from `.env` and any PowerShell environment overrides. The PowerShell loop copies the resolved values into that shell's process environment without printing them. Uvicorn, the database setup script, and the verification scripts inherit the variables. The shared `app/core/db.py` reads them with `os.environ`.

Run `python -m database.setup_db` again to apply the schema to an existing database and fill in missing fixtures. Setup preserves current inventory and backfills the initial `PLACED` event for older orders using their creation timestamp. Setup matches customers by email, restaurants by name, and menu items by name within a restaurant. PostgreSQL applies the initial role and password when it first creates the data directory. Changing `.env` later requires updating the existing database credentials as well. [PostgreSQL official image documentation](https://hub.docker.com/_/postgres)

## Local Redis

Start the optional Redis service with `docker compose up -d --wait redis`. It listens on `127.0.0.1:56379` and uses ephemeral keys. `REDIS_URL` defaults to `redis://127.0.0.1:56379/0`. To import cache settings from `.env` without displaying them, use PowerShell before starting Uvicorn.

```powershell
docker compose config --environment |
    Where-Object { $_ -cmatch '^(REDIS_URL|REDIS_CACHE_(TTL_SECONDS|NEGATIVE_TTL_SECONDS|TTL_JITTER_SECONDS))=' } |
    ForEach-Object {
        $name, $value = $_ -split '=', 2
        [Environment]::SetEnvironmentVariable($name, $value, 'Process')
    }
```

FastAPI keeps one Redis client and connection pool per worker, with one-second connect and command timeouts by default. Startup probes Redis with `PING` and logs a warning if it is unavailable. `/health` remains a liveness check, and PostgreSQL remains the source of truth. The lifespan closes the Redis pool on shutdown. [redis-py async connection examples](https://redis.readthedocs.io/en/stable/examples/asyncio_examples.html)

Use `docker compose exec redis redis-cli` to try the commands interactively.

```text
PING
SET dispatch:demo:value '{"restaurant_id":1}'
GET dispatch:demo:value
EXISTS dispatch:demo:value
EXPIRE dispatch:demo:value 10
TTL dispatch:demo:value
INCR dispatch:demo:counter
DEL dispatch:demo:value dispatch:demo:counter
```

Run `.\.venv\Scripts\python.exe -m experiments.check_redis` with the PostgreSQL settings loaded and both services running. It exercises the app’s Redis client with temporary keys and checks JSON round-trip, expiry, connection reuse, and shutdown cleanup. `TTL` returns remaining seconds, `-1` for a key without expiration, and `-2` for a missing key. [Redis TTL command](https://redis.io/docs/latest/commands/ttl/)

| Command | Observed result with Redis 8.12.2 |
| --- | --- |
| `PING` | `PONG` in `redis-cli` and `True` through redis-py |
| `SET`, `GET`, `EXISTS` | `True`, the stored JSON string, and `1`. Decoding the JSON reproduced the original Python object. |
| `EXPIRE`, `TTL` | `EXPIRE` returned `True`. `TTL` went from `-1` to `2` and then `-2` after expiration. `GET` returned `None` and `EXISTS` returned `0`. |
| `INCR`, `DEL` | `INCR` returned `1` then `2`. `DEL` returned `1`, and `EXISTS` on the deleted key returned `0`. |

The probe observed the same Redis server connection ID before and after the commands. A separate connection confirmed that the app's connection disappeared after lifespan shutdown.

All 46 existing integration tests passed with the Dispatch Redis container stopped. PostgreSQL’s row snapshots and container start time matched before and after verification. Both services were healthy afterward.

## Restaurant cache

Restaurant reads check Redis first and query PostgreSQL on a miss. A successful result is serialized through the endpoint’s Pydantic schema and written with its expiration in one Redis `SET` command. A confirmed missing restaurant writes a distinct marker for detail and menu reads, and a marker hit returns the same `404`. An existing empty menu stays a successful `[]`. PostgreSQL exceptions propagate and leave the response key unwritten. Hits, negative hits, and misses are logged at `INFO`. Redis failures are logged at `WARNING`, and requests can fall back to PostgreSQL. [Redis SET command](https://redis.io/docs/latest/commands/set/)

| Setting | Default | Purpose |
| --- | ---: | --- |
| `REDIS_CACHE_TTL_SECONDS` | 60 | Base lifetime for a successful cached response |
| `REDIS_CACHE_TTL_JITTER_SECONDS` | 10 | Random offset from −10 to +10 seconds by default. Use `0` for deterministic TTLs. |
| `REDIS_CACHE_NEGATIVE_TTL_SECONDS` | 10 | Fixed lifetime for a confirmed missing restaurant |

Positive entries get at least one second of TTL. Negative entries use their own fixed expiration. Invalid settings fall back to their defaults.

| Read | Redis key |
| --- | --- |
| Restaurant list | `dispatch:restaurants:list` |
| Restaurant detail | `dispatch:restaurants:{restaurant_id}` |
| Restaurant menu | `dispatch:restaurants:{restaurant_id}:menu` |

Successful direct orders, paid cart checkouts, and cancellations delete only the affected restaurant’s menu key after PostgreSQL commits. Declines, rejected operations, and rollbacks leave Redis untouched. If the deletion fails, the API still returns the committed result and the cache entry keeps its existing TTL. Inventory validation, order placement, cart checkout, and payments use PostgreSQL directly. [Redis DEL command](https://redis.io/docs/latest/commands/del/)

**Restaurant reads are eventually consistent.** A read can hit old stock between commit and deletion. A cache miss can also read old stock just before the commit, then populate that old value after the writer has deleted the key. The stale value can remain for its full jittered TTL starting at that late write. A failed deletion can also leave old data in place until expiry. A newly added restaurant can remain hidden behind a negative entry for the rest of its negative TTL. [Cache-aside consistency](https://learn.microsoft.com/en-us/azure/architecture/patterns/cache-aside)

On a miss, Dispatch acquires a lock for the cache key with `SET NX PX` and a unique token. The owner checks the cache again before querying PostgreSQL. Competing readers wait asynchronously and retry every 50 ms, with a two-second wait budget. If the budget expires or Redis fails, the request can read PostgreSQL directly. Locks expire after five seconds, and `DELEX … IFEQ` releases a lock only when the token still matches. This command requires Redis 8.4 or newer. [Redis distributed locking guidance](https://redis.io/docs/latest/develop/clients/patterns/distributed-locks/) · [Redis DELEX command](https://redis.io/docs/latest/commands/delex/)

The lock coordinates cache population only. A slow owner can outlive its lease, and a waiting request can reach PostgreSQL when its wait budget expires. Both cases can lead to overlapping retrievals. An expired owner can still finish and populate a value. Order writes do not take cache locks, so the stale-population race above still applies. PostgreSQL continues to control inventory and payments.

Checkpoint 3.4A measured 300 PostgreSQL reads across three 100-request cold bursts before stampede protection and three reads afterward. Both variants returned zero errors. Throughput was about 91.8 requests per second in both runs, and median latency rose from 685.96 to 754.01 ms. All 67 tests passed. [Methodology, latency percentiles, and raw results](experiments/results/checkpoint_3.4a/README.md)

Checkpoints 3.4B and 3.4C reduced 20 repeated missing requests from 20 PostgreSQL retrievals to one per route, with all responses still returning `404`. The 40 positive TTL samples ranged from 50 to 70 seconds. All 71 tests passed, and the eight Uvicorn tests also passed with Redis stopped. [Verification results and limitations](experiments/results/checkpoint_3.4bc/README.md)

## Place a demonstration order

Keep Dispatch bound to `127.0.0.1` while authentication and authorization are deferred. Anyone who can reach the server can place or read orders using demonstration IDs.

Look up the seeded customers after running the database setup module. Check the restaurant and menu IDs with the restaurant endpoints before using the example.

The checkpoint database seeded Anjali Rao (`1`), Kabir Shah (`2`), and Meera Nair (`3`). Use the lookup below if IDs differ in your database.

```powershell
docker compose exec -T db psql -U $env:POSTGRES_USER -d $env:POSTGRES_DB -c 'SELECT id, name, email FROM customers ORDER BY id;'

$order = @{
    customer_id = 1
    restaurant_id = 1
    items = @(@{
        menu_item_id = 1
        quantity = 2
    })
} | ConvertTo-Json -Depth 4
$placed = Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8000/orders' -ContentType 'application/json' -Body $order
$placed
```

The server calculates `total_price_paise` from database prices and stores `unit_price_paise` on each item. A successful order starts in `PLACED`. Missing customers and restaurants return `404`. A closed restaurant, unavailable item, or insufficient stock returns `409`. Empty orders, duplicate items, invalid quantities, and items outside the restaurant's menu return `422`. Repeating a successful `POST` creates another order.

Placement deducts stock in ascending menu-item ID order. Each conditional `UPDATE` waits for a competing writer and rechecks the stock predicate against the current row. Taking the write lock directly avoids shared-to-write lock upgrades on menu rows. If any item fails or an order write raises an error, the same transaction rolls back every deduction and order write. [PostgreSQL transaction isolation](https://www.postgresql.org/docs/17/transaction-iso.html#XACT-READ-COMMITTED) · [PostgreSQL row locks](https://www.postgresql.org/docs/17/explicit-locking.html#LOCKING-ROWS)

## Move an order through its lifecycle

The normal path is `PLACED → ACCEPTED → PREPARING → READY → OUT_FOR_DELIVERY → DELIVERED`. `PLACED` and `ACCEPTED` can also move to `CANCELLED`. `DELIVERED` and `CANCELLED` are terminal.

The status request supplies `expected_status` and the requested `status`. For the order placed above, advance it to `ACCEPTED` and read its history.

```powershell
$orderUrl = "http://127.0.0.1:8000/orders/$($placed.id)"
$change = '{"expected_status":"PLACED","status":"ACCEPTED"}'
Invoke-RestMethod -Method Patch -Uri "$orderUrl/status" -ContentType 'application/json' -Body $change
Invoke-RestMethod -Uri "$orderUrl/history"
```

Each update succeeds only if the stored status still matches the expected one. A disallowed edge or a stale expected status returns `409`. Unknown status values return `422`. Cancellation restores the order quantities in ascending menu-item ID order. The status change, stock restoration, and history event commit together.

## Cart and simulated checkout

Use a demonstration customer ID and a menu item from the same restaurant as any items already in the cart. Adding the same item increases its quantity. Use `PATCH` with `{"quantity":3}` to replace it or `DELETE` to remove it. Removing the last item allows the customer to add items from a different restaurant. Prices come from the menu, and items in a cart do not reserve stock.

```powershell
$cartUrl = 'http://127.0.0.1:8000/customers/1/cart'
$item = '{"menu_item_id":1,"quantity":2}'
Invoke-RestMethod -Method Post -Uri "$cartUrl/items" -ContentType 'application/json' -Body $item
Invoke-RestMethod -Uri $cartUrl
$attempt = '{"payment_outcome":"SUCCESS"}'
Invoke-RestMethod -Method Post -Uri "$cartUrl/checkout" -ContentType 'application/json' -Body $attempt
```

Checkout and edits lock the same persistent customer cart row. Successful checkout commits the stock deduction, order, initial history, simulated payment, and cart clearing together. Choose `FAILURE` to record a simulated decline. The response is `402` with the declined payment and a null order, and the cart is available for retry. Checkout recalculates the order total using the effective menu prices when it deducts inventory. The simulation accepts a caller-selected outcome and uses no external payment gateway. [PostgreSQL row locks](https://www.postgresql.org/docs/17/explicit-locking.html#LOCKING-ROWS)

A cancellation of a paid order restores inventory and writes one full refund for the captured amount in the same transaction. Existing orders and orders created directly through `POST /orders` can still be cancelled and have their stock restored. Checkout serialization prevents buying the same contents twice. A later checkout can purchase newly added contents.

## Integration tests

For the full suite, start both Compose services and the Uvicorn server. In a second PowerShell window at the repository root, repeat the PostgreSQL environment-loading loop above and run discovery.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -t . -v
```

Run the live HTTP subset on its own with the following command.

```powershell
.\.venv\Scripts\python.exe -m unittest -v tests.test_restaurants
```

This subset sends real HTTP requests to port `8000`. Set `DISPATCH_TEST_PORT` in the test shell if Uvicorn uses a different port. The empty-menu test temporarily inserts and cleans up one restaurant without using the identity sequence. This subset also works when Redis is stopped.

Run the pool, order, lifecycle, and cart suites from PowerShell with the same database environment loaded. They start the app through FastAPI's test client and connect to real PostgreSQL.

```powershell
.\.venv\Scripts\python.exe -m unittest -v tests.test_pool tests.test_orders tests.test_order_lifecycle tests.test_carts
```

Run those suites against the local development database. The tests use short-lived database locks and temporary constraints to force failures and verify rollback. They clean up their fixtures afterward.

For the cache tests, start both Compose services and load the PostgreSQL settings in PowerShell.

```powershell
.\.venv\Scripts\python.exe -m unittest -v tests.test_cache tests.test_stampede
```

The cache suite uses Redis database `15` by default and cleans up its fixture keys. Use `DISPATCH_TEST_REDIS_URL` to point it at a different dedicated test database.

Checkpoint 3.2 passed seven cache tests with Redis running and all 46 existing tests with Redis stopped. Warm reads on all three routes matched the uncached responses byte for byte and made zero PostgreSQL retrieval calls. The expiration test observed `TTL` values of `2`, `-2`, and `2` after repopulation. A forced Redis write error still returned `200`, and PostgreSQL snapshots matched before and after verification.

Checkpoint 3.3 passed all 59 integration tests with Redis running. The next menu read showed new stock after order placement, checkout, and cancellation. A forced Redis deletion failure still returned `201`, and the old stock disappeared when the test key expired. PostgreSQL snapshots matched before and after verification. [Checkpoint 3.3 results](docs/PROGRESS.md#checkpoint-33--cache-consistency-and-invalidation)

Checkpoint 2.3 passed all 27 integration tests against PostgreSQL 17.11. Each 100-request trial sold exactly 10 available units, rejected 90 orders for insufficient stock, and left zero stock on the contested item. The overlapping-item and rollback tests passed, and demonstration inventory matched its post-migration snapshot. [Concurrency results and methodology](experiments/results/checkpoint_2.3/README.md)

Checkpoint 2.4 passed all 34 integration tests. Every competing status race returned one `200` and one `409`. Concurrent cancellation restored stock once, and a forced history-insert failure rolled back cancellation and stock restoration. [Lifecycle concurrency results](experiments/results/checkpoint_2.4/README.md)

Checkpoint 2.5 passed all 46 integration tests. Each duplicate-checkout trial produced one order and one payment, and each paid cancellation race recorded one refund. Forced checkout and cancellation failures rolled back their writes. [Cart and payment concurrency results](experiments/results/checkpoint_2.5/README.md)

## Benchmark

Start the benchmark server in the PowerShell window with the database environment loaded. Run the client command in a second window from the project directory.

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8015 --workers 1 --loop asyncio:SelectorEventLoop --http h11 --no-access-log
```

```powershell
.\.venv\Scripts\python.exe -m experiments.benchmark_api --port 8015
```

The client rotates through the restaurant list, restaurant `1`, and its menu. Each concurrency level uses one warm-up and three measured trials with persistent HTTP connections. The client and server share one machine and use the small seeded database. These measurements describe local behavior under that workload.

Checkpoint 1.5 measured 234.71 synchronous and 348.08 asynchronous requests per second at 100 clients, with zero errors in both runs. At 50 clients, async throughput rose and p95 increased from 356.99 ms to 360.72 ms. See the [benchmark results and trial ranges](docs/PROGRESS.md#checkpoint-15--asynchronous-database-access-and-benchmarking).

The stampede benchmark starts the application in-process. Run it from the root with both services running and the PostgreSQL settings loaded. Use an unused report filename to preserve earlier samples.

```powershell
$env:REDIS_URL = 'redis://127.0.0.1:56379/13'
$env:REDIS_CACHE_TTL_SECONDS = '60'
$env:REDIS_CACHE_TTL_JITTER_SECONDS = '0'
.\.venv\Scripts\python.exe -m experiments.benchmark_stampede --label protected --output experiments/results/stampede-local.json
```

The repository refactor passed all 71 tests before and after the move. The live OpenAPI document matched across all 14 operations, all eight HTTP tests passed during a Redis outage, and row snapshots matched across all ten PostgreSQL tables. Both relocated benchmarks ran successfully. [Refactor verification](docs/PROGRESS.md#repository-organization-and-readability-refactor)

See [project progress](docs/PROGRESS.md) for verified results and [project instructions](AGENTS.md) for the roadmap and checkpoint boundaries.
