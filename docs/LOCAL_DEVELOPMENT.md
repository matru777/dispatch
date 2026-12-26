# Host development and API examples

These commands run Python and Vite on the host with infrastructure in Docker Compose. Use the [containerized quick start](../README.md#containerized-dispatch) for the packaged stack. Run PowerShell commands from the repository root unless a step says otherwise.

Use Python 3.12, Git and Docker Compose. Create a virtual environment and install the pinned dependencies. The optional Kafka client is required for the full regression suite and the event workers.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-kafka.txt
```

## Local HTTP server

Start PostgreSQL and Redis, apply the database migrations, and load the [authentication settings](#authentication-and-local-provisioning). In that same PowerShell window, start Uvicorn with the virtual environment's Python.

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --loop asyncio:SelectorEventLoop --no-proxy-headers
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

## Authentication and local provisioning

Run `.\.venv\Scripts\python.exe -m database.setup_db` with the database settings loaded. Existing customers, restaurants, and delivery partners retain their records. The account migration gives them no login until one is provisioned. Start Redis for registration and login.

Generate a private signing key once, then load the same key into the environment of each API process. This PowerShell command generates a key for a fresh local session without printing it. If you keep it for subsequent sessions, store it privately and keep it out of Git.

```powershell
$env:AUTH_JWT_SECRET = (.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))")
```

Start [Uvicorn on loopback](#local-http-server). Create a customer with `POST /auth/register` using `name`, `email`, and `password`. Passwords must contain 12–128 characters. Public registration always creates a customer account. Sign in with `POST /auth/login` using `email` and `password`. For local PowerShell examples, these commands keep the password out of the command text and the token out of the printed output.

```powershell
$base = 'http://127.0.0.1:8000'
$credential = Get-Credential -Message 'Email and password for Dispatch'
$body = @{ email = $credential.UserName; password = $credential.GetNetworkCredential().Password }
try {
    $registration = @{ name = 'Demo Customer'; email = $body.email; password = $body.password }
    Invoke-RestMethod -Method Post -Uri "$base/auth/register" -ContentType 'application/json' -Body ($registration | ConvertTo-Json)
    $customer = Invoke-RestMethod -Method Post -Uri "$base/auth/login" -ContentType 'application/json' -Body ($body | ConvertTo-Json)
} finally {
    Remove-Variable body, registration, credential
}
$customerId = $customer.account.customer_id
$customerHeaders = @{ Authorization = "Bearer $($customer.access_token)" }
```

For a provisioned account, call login with its email and password and skip the registration request. Use the following CLI from a trusted local terminal with the PostgreSQL settings loaded. It prompts for the password twice. Supply the ID of an existing business record for a customer, restaurant, or courier. An admin account has no linked record.

```powershell
.\.venv\Scripts\python.exe -m app.provision_account ADMIN admin@example.com
.\.venv\Scripts\python.exe -m app.provision_account RESTAURANT restaurant@example.com --record-id 1
.\.venv\Scripts\python.exe -m app.provision_account DELIVERY_PARTNER courier@example.com --record-id 1
.\.venv\Scripts\python.exe -m app.provision_account CUSTOMER existing-customer@example.com --record-id 1
```

Use actual local record IDs in these examples. An admin creates a courier's business record through `POST /delivery-partners` before provisioning the courier login. A record or email can be linked once.

| Operation | Permission |
| --- | --- |
| Browse restaurants and menus, check health, register, sign in | Public |
| Place an order, list customer orders, edit a cart, check out | Authenticated customer acting as themselves |
| Read order detail or history | Owning customer, owning restaurant, actively assigned rider, or admin |
| Accept, prepare, mark ready, or cancel where allowed | Owning restaurant. The owning customer can also cancel where allowed. |
| Record pickup or delivery | Actively assigned rider only |
| Create or list courier records, manually assign an order | Admin |
| Read a courier profile, update availability and location | Rider can act on their own record. Admin can read courier profiles. |
| Open live tracking or read its snapshot | Owning customer, with local-only tracking enabled |

Use `Authorization: Bearer …` on protected HTTP requests. Missing or invalid credentials return `401`. A conflicting customer or rider ID returns `403`. Order reads outside an account's scope return `404`. Login throttles by IP and email, and registration throttles by IP. Repeated attempts return `429` with `Retry-After`. If Redis is unavailable, password login and registration return `503`. Existing JWTs can still authenticate against PostgreSQL.

Access tokens expire after 15 minutes by default. `AUTH_ACCESS_TTL_SECONDS` accepts 60–3600 seconds. Discard the token to sign out locally. Copied tokens remain usable until expiry while the account and signing key remain valid. The application has no refresh token or per-token revocation. Keep the API on loopback for this checkpoint.

## Retrying order placement and checkout

Run `python -m database.setup_db` to apply the idempotency migration to an existing database. Both purchase routes accept an optional, case-sensitive `Idempotency-Key` of 1–128 characters using letters, digits, `.`, `_`, `~`, or `-`. Generate one key per intended purchase and reuse it for retries of that purchase. Without a key, requests follow the existing flow.

Run either example with the customer credentials above and valid restaurant and menu IDs. The checkout example needs a populated cart. Repeat the same POST with the same key if the HTTP response is lost.

```powershell
$base = 'http://127.0.0.1:8000'
$orderKey = [guid]::NewGuid().ToString()
Invoke-RestMethod -Method Post -Uri "$base/orders" -Headers @{Authorization = $customerHeaders.Authorization; 'Idempotency-Key' = $orderKey} -ContentType 'application/json' -Body '{"restaurant_id":1,"items":[{"menu_item_id":1,"quantity":1}]}'

$checkoutKey = [guid]::NewGuid().ToString()
Invoke-RestMethod -Method Post -Uri "$base/customers/$customerId/cart/checkout" -Headers @{Authorization = $customerHeaders.Authorization; 'Idempotency-Key' = $checkoutKey} -ContentType 'application/json' -Body '{"payment_outcome":"SUCCESS"}'
```

The same customer, operation, key, and validated inputs replay the original `201` and response snapshot. Changing the inputs for a completed key returns `409`. Invalid keys return `422`. The direct-order fingerprint includes the restaurant and sorted item quantities. Checkout fingerprints the payment outcome within the customer’s scope, so a retry works after the cart is cleared or refilled. A rolled-back transaction leaves the key free. A simulated decline still records a payment attempt and returns `402`. Only successful purchases are saved for replay.

Keys are retained for the life of the customer record, with no TTL or automatic cleanup. The customer scope comes from the authenticated account. [Transaction flow](CODEBASE_GUIDE.md#api-idempotency)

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

Start the optional Redis service with `docker compose up -d --wait redis`. It listens on `127.0.0.1:56379` and uses ephemeral keys. `REDIS_URL` defaults to `redis://127.0.0.1:56379/0`. To import Redis settings from `.env` without displaying them, use PowerShell before starting Uvicorn.

```powershell
docker compose config --environment |
    Where-Object { $_ -cmatch '^REDIS_(URL|CACHE_[A-Z_]+|RATE_LIMIT_[A-Z_]+)=' } |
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

## Local Kafka demo

Kafka is an opt-in Compose service. The demo uses the official JVM image `apache/kafka:4.1.2` in single-node KRaft mode and the pinned `aiokafka==0.15.0` client. Install the optional client in the project virtual environment. The standard FastAPI requirements and startup use the existing stack. [Apache Kafka Docker image](https://kafka.apache.org/41/getting-started/docker/) · [aiokafka Windows wheels](https://pypi.org/project/aiokafka/0.15.0/#files)

From the project root with the local `.env` in place, run these PowerShell commands. The explicit topic command is safe to repeat and creates one partition with one replica on a fresh broker. [Apache Kafka single-node example](https://github.com/apache/kafka/blob/4.1.2/docker/examples/docker-compose-files/single-node/plaintext/docker-compose.yml)

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-kafka.txt
docker compose --profile kafka up -d --wait --wait-timeout 120 kafka
docker compose --profile kafka exec -T kafka /opt/kafka/bin/kafka-topics.sh `
    --bootstrap-server kafka:29092 --create --if-not-exists `
    --topic dispatch.demo.events --partitions 1 --replication-factor 1
.\.venv\Scripts\python.exe -m experiments.kafka_producer
.\.venv\Scripts\python.exe -m experiments.kafka_consumer --offset 0 --count 3
```

The producer waits for broker acknowledgments and prints the topic, partition, offset, key, and JSON event. It uses the order ID as the key so events for an order can be routed to the same partition when using multiple partitions. Rerunning the producer appends another batch. The consumer reads partition `0` from the requested offset and prints decoded events. Use the first offset reported by the producer to read a later batch. The scripts default to `127.0.0.1:59092` and accept the `KAFKA_BOOTSTRAP_SERVERS` environment variable. Each script allows up to 15 seconds for its work and a separate 5 seconds for cleanup. [aiokafka producer](https://aiokafka.readthedocs.io/en/stable/producer.html) · [aiokafka consumer](https://aiokafka.readthedocs.io/en/stable/consumer.html)

### How the listeners work

| Listener | Address used by the peer | Purpose |
| --- | --- | --- |
| `HOST` | `127.0.0.1:59092` | Windows Python connects through a localhost-only Docker port mapping to port `9092` in the container. |
| `INTERNAL` | `kafka:29092` | Clients on the Compose network and the container health check use the Compose service name. |
| `CONTROLLER` | `kafka:29093` | The KRaft node uses this internal listener for controller traffic. |

`KAFKA_LISTENERS` tells Kafka where to bind inside the container. `KAFKA_ADVERTISED_LISTENERS` tells Kafka which addresses to return to clients in broker metadata after bootstrap. A host client needs the published Windows address for both steps. Port `29093` stays inside Docker, and the controller location comes from `KAFKA_CONTROLLER_QUORUM_VOTERS`. [Versioned listener example](https://github.com/apache/kafka/blob/4.1.2/docker/examples/docker-compose-files/single-node/plaintext/docker-compose.yml)

The `kafka_data` volume holds the event log and KRaft metadata across normal restarts. To replay the same batch after restarting, run `docker compose --profile kafka restart kafka`, wait for health with the `up --wait` command above, and rerun only the consumer. The demo uses plaintext local traffic and one replica, so there is no replica failover. Offsets identify records within a partition. This consumer replays from an explicit offset and does not commit consumer progress. [Checkpoint 4.1 verification](PROGRESS.md#checkpoint-41--kafka-infrastructure-and-producer-consumer-demo)

## Order events and workers

Start Kafka and install the optional dependency as shown above. Create the order topic once. The command is safe to repeat. It creates three partitions with one replica on a fresh broker.

```powershell
docker compose --profile kafka exec -T kafka /opt/kafka/bin/kafka-topics.sh `
    --bootstrap-server kafka:29092 --create --if-not-exists `
    --topic dispatch.order.events --partitions 3 --replication-factor 1
```

Run `.\.venv\Scripts\python.exe -m database.setup_db` with the [PostgreSQL settings loaded](#local-postgresql). Setup applies the idempotent [outbox](../database/0043_outbox_events.sql) and [consumer](../database/0044_consumer_processing.sql) migrations. Set `$env:KAFKA_ORDER_EVENTS_ENABLED = 'true'` in the Uvicorn window before starting the [API](#local-http-server). With the flag enabled, each supported operation writes its event in the same transaction as the order, payment, or status change. Both writes commit or roll back together. The API can start and accept orders during a Kafka outage. Event creation is off by default.

Create the dead-letter topic on the same broker. The command is safe to repeat.

```powershell
docker compose --profile kafka exec -T kafka /opt/kafka/bin/kafka-topics.sh `
    --bootstrap-server kafka:29092 --create --if-not-exists `
    --topic dispatch.order.events.dlq --partitions 1 --replication-factor 1
```

Start the relay and each consumer in separate PowerShell windows with the PostgreSQL settings loaded in each. The relay drains pending events even if the API's enqueue flag is off. All workers use `KAFKA_BOOTSTRAP_SERVERS`, defaulting to `127.0.0.1:59092`. Consumers use `KAFKA_ORDER_EVENTS_DLQ_TOPIC`, defaulting to `dispatch.order.events.dlq`. Press Ctrl+C for graceful shutdown.

```powershell
.\.venv\Scripts\python.exe -m app.workers.outbox_relay
.\.venv\Scripts\python.exe -m app.workers.order_event_worker notifications
.\.venv\Scripts\python.exe -m app.workers.order_event_worker analytics
```

Both consumers process one record at a time. Notifications persist a row in `simulated_notifications`, and analytics increments a count by event type in `order_event_counters`. Each effect shares a transaction with `INSERT ... ON CONFLICT DO NOTHING` into `processed_events`. The composite key `(consumer_name, event_id)` lets the two roles apply their respective effects independently. Group IDs default to `dispatch.order.notifications` and `dispatch.order.analytics`. A different group ID for the same role replays records against the same deduplication history. [PostgreSQL conflict handling](https://www.postgresql.org/docs/17/sql-insert.html)

Direct placements and successful checkouts enqueue `ORDER_PLACED` with `customer_id`, `restaurant_id`, `total_price_paise` and `source` (`direct` or `checkout`). Status changes, including cancellation, enqueue `ORDER_STATUS_CHANGED`. The relay uses the decimal order ID as the Kafka key and sends the original event JSON. A cancellation event looks like this.

```json
{
  "event_id": "298ad74c-08f8-4464-84b9-f16a3677f26a",
  "event_type": "ORDER_STATUS_CHANGED",
  "order_id": 42,
  "occurred_at": "2026-12-20T09:30:00Z",
  "schema_version": 1,
  "payload": {"previous_status": "ACCEPTED", "status": "CANCELLED"}
}
```

### Reliability and ordering

Each relay claims one due outbox row with `FOR UPDATE SKIP LOCKED`. The claim holds only that outbox row across the two-second acknowledgment wait. An earlier unpublished row blocks later rows for that order, including during backoff. An acknowledged send marks the row published. Send failures retain the original event ID and schedule delays of 1, 2, 4 seconds and so on, capped at 60 seconds. Broker startup failures leave the queue intact while the relay reconnects. [PostgreSQL queue locking](https://www.postgresql.org/docs/17/sql-select.html)

Producer idempotency covers Kafka's producer retries. A crash after acknowledgment and before the PostgreSQL mark can still cause another send with the same `event_id`. A send can also reach Kafka after the relay's wait expires. That relay waits for the in-flight send outside PostgreSQL before attempting another send. The relay preserves the queued head of each order, and Kafka orders records by append offset within a partition. Delayed sends and duplicates can still affect the sequence consumers observe. Consumers can replay after processing and before committing their offsets. A repeatedly failing event keeps later events for that order pending, and published rows remain in PostgreSQL. [aiokafka send semantics](https://aiokafka.readthedocs.io/en/stable/producer.html) · [Checkpoint 4.3 results](PROGRESS.md#checkpoint-43--transactional-outbox)

The consumer commits `offset + 1` for the source partition after the database transaction completes, a duplicate is recognized, or the dead-letter producer acknowledges an invalid record. Database connection failures and dead-letter send failures retry the current record at 1, 2, 4 seconds and so on, capped at 60 seconds. Processing in that worker waits behind the retry. A failed offset commit or reassignment while processing stops the worker so a restart resumes from Kafka's stored offset. [aiokafka manual commits](https://aiokafka.readthedocs.io/en/stable/consumer.html#manual-vs-automatic-committing)

Invalid records go to the dead-letter topic with their original key, value, and headers encoded as Base64, along with source coordinates and validation errors. Both consumer roles can dead-letter the same source record. A replay after acknowledgment and before offset commit can produce another copy. An unavailable dead-letter destination leaves the source offset pending. The deduplication records are retained so a replay with the same event ID skips the database effect. [Checkpoint 4.4 verification](PROGRESS.md#checkpoint-44--reliable-and-idempotent-consumer-processing)

### Reproduce the Kafka behavior check

The following commands create a fresh test topic, run the independent group and offset-resume checks, and remove the test topic. The demo and business topics are outside this experiment.

```powershell
$topic = 'dispatch.order.verify.' + [guid]::NewGuid().ToString('N')
docker compose --profile kafka exec -T kafka /opt/kafka/bin/kafka-topics.sh `
    --bootstrap-server kafka:29092 --create --topic $topic --partitions 3 --replication-factor 1
.\.venv\Scripts\python.exe -m experiments.verify_order_events --topic $topic
docker compose --profile kafka exec -T kafka /opt/kafka/bin/kafka-topics.sh `
    --bootstrap-server kafka:29092 --delete --topic $topic
```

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

Checkpoint 3.4A measured 300 PostgreSQL reads across three 100-request cold bursts before stampede protection and three reads afterward. Both variants returned zero errors. Throughput was about 91.8 requests per second in both runs, and median latency rose from 685.96 to 754.01 ms. All 67 tests passed. [Methodology, latency percentiles, and raw results](../experiments/results/checkpoint_3.4a/README.md)

Checkpoints 3.4B and 3.4C reduced 20 repeated missing requests from 20 PostgreSQL retrievals to one per route, with all responses still returning `404`. The 40 positive TTL samples ranged from 50 to 70 seconds. All 71 tests passed, and the eight Uvicorn tests also passed with Redis stopped. [Verification results and limitations](../experiments/results/checkpoint_3.4bc/README.md)

## Distributed rate limiting

Rate limiting is off by default. Set the environment variables below before starting Uvicorn. Workers enforcing a common budget must use the same Redis database and settings.

| Setting | Default | Purpose |
| --- | ---: | --- |
| `REDIS_RATE_LIMIT_ENABLED` | `false` | Set to `true` or `1` to enable |
| `REDIS_RATE_LIMIT_CAPACITY` | 60 | Positive integer burst capacity |
| `REDIS_RATE_LIMIT_REFILL_PER_SECOND` | 10 | Positive token refill rate. Fractional rates are supported. |

Middleware runs before routing and caching. It shares a bucket across business endpoints and HTTP methods for each connection IP. Keep `--no-proxy-headers` in the Uvicorn command so clients cannot change their bucket using `X-Forwarded-For`. Health and API documentation endpoints are exempt, including the Swagger OAuth redirect. Invalid settings cause startup to fail when the limiter is enabled. [Uvicorn proxy-header settings](https://uvicorn.dev/settings/#http)

A fresh bucket starts full. For each request Redis evaluates `min(capacity, tokens + elapsed_seconds * refill_rate)` and spends one token if available. Lua uses Redis server time and performs the read, refill, decision, and write without other Redis commands interleaving. The per-IP Redis hash stores fractional tokens and a microsecond timestamp under `dispatch:rate-limit:ip:{ip}`. The key expires after enough inactivity to refill an empty bucket. [Redis Lua scripting](https://redis.io/docs/latest/develop/programmability/eval-intro/) · [Redis TIME](https://redis.io/docs/latest/commands/time/)

Rejected requests receive `429` with `Retry-After` rounded up to whole seconds. Redis failures log a warning and allow the request through. This keeps PostgreSQL-backed endpoints available during an outage and suspends throttling while Redis is unavailable. IP-based buckets are shared by clients behind the same NAT or proxy. Redis restarts or evictions can reset a bucket, and server clock adjustments can affect refill timing. [Checkpoint 3.5 benchmark](../experiments/results/checkpoint_3.5/README.md)

## Place a demonstration order

Sign in as a [customer](#authentication-and-local-provisioning) and check the restaurant and menu IDs before placing the order. The API takes the customer ID from your account.

```powershell
$order = @{
    restaurant_id = 1
    items = @(@{
        menu_item_id = 1
        quantity = 2
    })
} | ConvertTo-Json -Depth 4
$placed = Invoke-RestMethod -Method Post -Uri "$base/orders" -Headers $customerHeaders -ContentType 'application/json' -Body $order
$placed
```

The server calculates `total_price_paise` from database prices and stores `unit_price_paise` on each item. A successful order starts in `PLACED`. A missing restaurant returns `404`. A closed restaurant, unavailable item, or insufficient stock returns `409`. Empty orders, duplicate items, invalid quantities, and items outside the restaurant's menu return `422`. Repeating a successful unkeyed `POST` creates another order.

Placement deducts stock in ascending menu-item ID order. Each conditional `UPDATE` waits for a competing writer and rechecks the stock predicate against the current row. Taking the write lock directly avoids shared-to-write lock upgrades on menu rows. If any item fails or an order write raises an error, the same transaction rolls back every deduction and order write. [PostgreSQL transaction isolation](https://www.postgresql.org/docs/17/transaction-iso.html#XACT-READ-COMMITTED) · [PostgreSQL row locks](https://www.postgresql.org/docs/17/explicit-locking.html#LOCKING-ROWS)

## Move an order through its lifecycle

The normal path is `PLACED → ACCEPTED → PREPARING → READY → OUT_FOR_DELIVERY → DELIVERED`. `PLACED` and `ACCEPTED` can also move to `CANCELLED`. `DELIVERED` and `CANCELLED` are terminal.

The status request supplies `expected_status` and the requested `status`. Use the owning restaurant's bearer token for acceptance, and the customer's token to read their history. For these examples, set `$restaurantHeaders` the same way as `$customerHeaders` with the restaurant's login token.

```powershell
$orderUrl = "http://127.0.0.1:8000/orders/$($placed.id)"
$change = '{"expected_status":"PLACED","status":"ACCEPTED"}'
Invoke-RestMethod -Method Patch -Uri "$orderUrl/status" -Headers $restaurantHeaders -ContentType 'application/json' -Body $change
Invoke-RestMethod -Uri "$orderUrl/history" -Headers $customerHeaders
```

Each update succeeds only if the stored status still matches the expected one. A disallowed edge or a stale expected status returns `409`. Unknown status values return `422`. Cancellation restores the order quantities in ascending menu-item ID order. The status change, stock restoration, and history event commit together.

## Cart and simulated checkout

Use the authenticated customer's ID and a menu item from the same restaurant as any items already in the cart. Adding the same item increases its quantity. Use `PATCH` with `{"quantity":3}` to replace it or `DELETE` to remove it. Removing the last item allows the customer to add items from a different restaurant. Prices come from the menu, and items in a cart do not reserve stock.

```powershell
$cartUrl = "$base/customers/$customerId/cart"
$item = '{"menu_item_id":1,"quantity":2}'
Invoke-RestMethod -Method Post -Uri "$cartUrl/items" -Headers $customerHeaders -ContentType 'application/json' -Body $item
Invoke-RestMethod -Uri $cartUrl -Headers $customerHeaders
$attempt = '{"payment_outcome":"SUCCESS"}'
Invoke-RestMethod -Method Post -Uri "$cartUrl/checkout" -Headers $customerHeaders -ContentType 'application/json' -Body $attempt
```

Checkout and edits lock the same persistent customer cart row. Successful checkout commits the stock deduction, order, initial history, simulated payment, and cart clearing together. Choose `FAILURE` to record a simulated decline. The response is `402` with the declined payment and a null order, and the cart is available for retry. Checkout recalculates the order total using the effective menu prices when it deducts inventory. The simulation accepts a caller-selected outcome and uses no external payment gateway. [PostgreSQL row locks](https://www.postgresql.org/docs/17/explicit-locking.html#LOCKING-ROWS)

A cancellation of a paid order restores inventory and writes one full refund for the captured amount in the same transaction. Existing orders and orders created directly through `POST /orders` can still be cancelled and have their stock restored. Checkout serialization prevents buying the same contents twice. A later checkout can purchase newly added contents.

## Delivery partners

Use an admin token to register and list couriers. After registration, [provision the courier account](#authentication-and-local-provisioning) using its returned ID and sign in as the rider. Set `$adminHeaders` and `$riderHeaders` to the matching bearer headers before running their respective commands.

| Route | Result |
| --- | --- |
| `POST /delivery-partners` | `201` with the new `OFFLINE` partner |
| `GET /delivery-partners` | Partners ordered by ID |
| `GET /delivery-partners/{partner_id}` | The requested partner |
| `PATCH /delivery-partners/{partner_id}/availability` | Set `AVAILABLE` or `OFFLINE` |
| `PATCH /delivery-partners/{partner_id}/location` | Save the latest coordinate pair and PostgreSQL timestamp |

```powershell
$base = 'http://127.0.0.1:8000/delivery-partners'
$partner = Invoke-RestMethod -Method Post -Uri $base -Headers $adminHeaders -ContentType 'application/json' -Body '{"name":"Demo Courier"}'
$url = "$base/$($partner.id)"
Invoke-RestMethod -Method Get -Uri $base -Headers $adminHeaders
Invoke-RestMethod -Method Get -Uri $url -Headers $riderHeaders
Invoke-RestMethod -Method Patch -Uri "$url/availability" -Headers $riderHeaders -ContentType 'application/json' -Body '{"availability":"AVAILABLE"}'
Invoke-RestMethod -Method Patch -Uri "$url/location" -Headers $riderHeaders -ContentType 'application/json' -Body '{"latitude":12.3456,"longitude":77.1234}'
```

Missing partner IDs return `404`. Invalid inputs return `422`. A partner marked `BUSY` is reserved for an active delivery and returns `409` on a client availability update. PostgreSQL stores the latest received point and its server timestamp. A newly registered partner has no location until the first update.

Latitude must be between −85.05112878 and 85.05112878, and longitude between −180 and 180, inclusive. Restaurants use the same bounds for their optional database coordinates. [Redis GEOADD coordinate limits](https://redis.io/docs/latest/commands/geoadd/) · [Delivery partner walkthrough](CODEBASE_GUIDE.md#delivery-partners)

All 117 tests passed, including eight delivery partner tests. In the concurrent availability test, both waiting requests returned `409` after the partner became `BUSY`. [Checkpoint results](PROGRESS.md#checkpoint-51--delivery-partner-foundation)

## Delivery assignment

Apply the schema with `.\.venv\Scripts\python.exe -m database.setup_db`. Give a demonstration restaurant a coordinate pair in PostgreSQL, register an `AVAILABLE` partner with a recent location near it, and move an order from that restaurant to `READY` using the existing status API. For example, set a local test restaurant's coordinates with the following SQL, substituting its ID.

```sql
UPDATE restaurants
SET latitude = 12.3456, longitude = 77.1234
WHERE id = 1;
```

```powershell
$orderId = 1 # Use your READY order ID.
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/orders/$orderId/assignment" -Headers $adminHeaders
```

The request returns `201` with the order ID, partner ID and assignment timestamps. It returns `404` for a missing order and `409` if the order is ineligible, is already assigned, the restaurant has no coordinates, or no eligible partner can be claimed within 15 km. Assigning sets the partner to `BUSY` and leaves the order `READY`. The assigned rider moves the order through `OUT_FOR_DELIVERY` to `DELIVERED`, which completes the assignment and returns the partner to `AVAILABLE` in the status transaction.

Redis searches at 5, 10 and 15 km. PostgreSQL checks availability, freshness and spherical distance, and ranks the eligible candidates. If Redis fails or yields no usable candidates, PostgreSQL searches within 15 km directly. The default location freshness is 30 seconds. Set `$env:DELIVERY_LOCATION_FRESHNESS_SECONDS = '30'` in the Uvicorn shell to configure it.

Location updates increment a PostgreSQL version before writing Redis. A Lua script compares versions and updates the GEO member and version together. If Redis restarts or misses updates, run this command with your PostgreSQL and Redis settings loaded.

```powershell
.\.venv\Scripts\python.exe -m app.workers.rebuild_delivery_geo
```

Rebuilding upserts from PostgreSQL and can run alongside location updates. It leaves orphan Redis members in place. PostgreSQL ignores them, and a full Redis reset followed by reconciliation clears them. A partly populated index can miss a closer partner when another Redis candidate is usable. Under contention, locked partners can be skipped, so a `409` can be temporary. Distance is straight-line on a sphere. [Redis GEOSEARCH](https://redis.io/docs/latest/commands/geosearch/) · [Codebase walkthrough](CODEBASE_GUIDE.md#delivery-assignment)

All 125 tests passed. Both eight-request assignment races produced one active assignment and zero duplicates. [Checkpoint results](PROGRESS.md#checkpoint-52--redis-geo-and-delivery-assignment) · [Benchmark results](../experiments/results/checkpoint_5.2/README.md)

## Automatic delivery assignment

Apply the [database setup](#local-postgresql), create the existing [order event and dead-letter topics](#order-events-and-workers), and start the API with `KAFKA_ORDER_EVENTS_ENABLED=true`. With PostgreSQL settings loaded in each PowerShell window, start the relay, delivery consumer, and one or more assignment workers.

```powershell
.\.venv\Scripts\python.exe -m app.workers.outbox_relay
.\.venv\Scripts\python.exe -m app.workers.order_event_worker delivery-assignment
.\.venv\Scripts\python.exe -m app.workers.delivery_assignment_worker
```

The `dispatch.order.delivery-assignment` group reads `dispatch.order.events`. It commits a READY event's Kafka offset after PostgreSQL records the event and queues the job together. Events for orders that already advanced or were assigned leave no new job. Other valid event types are ignored. Invalid payloads use the existing DLQ.

The job worker uses the same search and assignment transaction as the manual endpoint. It claims due work with `SKIP LOCKED`, releases the claim transaction before Redis discovery, and checks the claim token before assigning. An unfinished claim becomes due again after 30 seconds. A manual or automatic assignment completes the job in the same transaction as the partner reservation. The worker stops retrying once the order leaves `READY`.

For orders still `READY`, unavailable partners and unset restaurant coordinates schedule a retry. Set `DELIVERY_ASSIGNMENT_RETRY_BASE_SECONDS` and `DELIVERY_ASSIGNMENT_RETRY_CAP_SECONDS` in the worker's shell to change the defaults of 2 and 60 seconds. The default sequence is 2, 4, 8, 16, 32, 60 seconds. Each worker also reads `DELIVERY_LOCATION_FRESHNESS_SECONDS` and the configured Redis URL. No partner availability is a job outcome and does not delay Kafka offsets. Pending jobs remain durable across worker restarts.

With event creation disabled, new transitions do not enqueue Kafka events. The dispatcher can still assign manually, and the running workers can drain jobs and events already recorded. The consumer starts at the retained beginning of the topic for a new group, checking each READY event against current database state. Existing READY orders without a retained event can be assigned manually. Jobs have no automatic expiry, and retries can continue while a READY order has no eligible partner. [Pipeline walkthrough](CODEBASE_GUIDE.md#automatic-delivery-assignment)

All 133 tests passed. The local pipeline experiment produced 34 active assignments with distinct partners and measured READY-to-assignment latency for sequential and concurrent workloads. [Checkpoint results](PROGRESS.md#checkpoint-53--automatic-delivery-assignment) · [Experiment](../experiments/results/checkpoint_5.3/README.md)

## Live delivery tracking

Tracking is opt-in and local-only. Install `requirements.txt` for the WebSocket protocol dependency. With PostgreSQL settings loaded, enable the routes and start Uvicorn on loopback with proxy headers disabled.

```powershell
$env:DELIVERY_TRACKING_ENABLED = 'true'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --loop asyncio:SelectorEventLoop --ws websockets-sansio --no-proxy-headers
```

Use the same path for the HTTP snapshot and the WebSocket. Sign in as the owning customer and supply the ID of an order with an active assignment. A same-origin browser client first sends an authenticated POST to the session endpoint, then opens the WebSocket with the cookie supplied by that response.

```powershell
$orderId = 1 # Use your assigned order ID.
Invoke-RestMethod "http://127.0.0.1:8000/orders/$orderId/tracking" -Headers $customerHeaders
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/orders/$orderId/tracking/session" -Headers $customerHeaders -SessionVariable trackingSession
# WebSocket URL for a local client that sends the tracking cookie
"ws://127.0.0.1:8000/orders/$orderId/tracking"
```

The HTTP snapshot includes order status, assigned partner ID, coordinates, database location timestamp and location version. A missing or inaccessible order returns `404` and an order without an active assignment returns `409`. The WebSocket sends `snapshot` and `update` messages. On delivery it sends `ended` and closes normally. The endpoints require a loopback peer and Host, and a browser Origin must match the server origin. The `HttpOnly`, `SameSite=Strict` tracking cookie is scoped to one order and lasts up to five minutes, capped by the JWT's remaining lifetime. An open socket closes with `4401` at expiry. An already-open socket can continue until expiry or delivery after the account is removed. Production mode keeps tracking disabled.

After a committed location change, Redis sends a best-effort notification on the assigned order's channel. The notification carries no coordinates. The subscriber reads the latest snapshot for the active assignment from PostgreSQL. A notification may be missed or several writes may collapse into one observed update. Reconnects always start with the latest database snapshot. While connected, the socket also checks PostgreSQL when no notifications arrive. Set `DELIVERY_TRACKING_REFRESH_SECONDS` to change the default five-second interval. A socket with a failed subscription falls back to polling until reconnect. [Redis Pub/Sub delivery semantics](https://redis.io/docs/latest/develop/pubsub/#delivery-semantics) · [Codebase walkthrough](CODEBASE_GUIDE.md#live-delivery-tracking)

All 140 tests passed. The live experiment verified delivery across separate Uvicorn processes and recorded 15.23 ms median and 17.18 ms p95 on loopback. [Checkpoint results](PROGRESS.md#checkpoint-54--live-delivery-tracking) · [Benchmark](../experiments/results/checkpoint_5.4/README.md)

## Local observability

Prometheus and Grafana run under the optional `observability` profile. Generate the two private files once from the repository root. The first supplies the Prometheus bearer credential, and the second supplies the initial Grafana admin password. Both files are ignored by Git.

```powershell
if (-not (Test-Path .observability-token)) {
    .\.venv\Scripts\python.exe -c "from pathlib import Path; import secrets; Path('.observability-token').write_text(secrets.token_urlsafe(32))"
}
if (-not (Test-Path .observability-grafana-password)) {
    .\.venv\Scripts\python.exe -c "from pathlib import Path; import secrets; Path('.observability-grafana-password').write_text(secrets.token_urlsafe(24))"
}
$env:DISPATCH_METRICS_TOKEN = (Get-Content .observability-token -Raw).Trim()
docker compose --profile observability up -d prometheus grafana
```

With the usual database and JWT settings loaded, start one Uvicorn process per scrape port. In the first API shell set `DISPATCH_METRICS_DB_SNAPSHOT=true` and use port `8010`. In a second shell load the same scrape token, set `DISPATCH_METRICS_DB_SNAPSHOT=false`, and use port `8011`.

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8010 --loop asyncio:SelectorEventLoop --no-proxy-headers --no-access-log
```

For each runtime worker, load the same scrape token and set `DISPATCH_WORKER_METRICS_PORT` in its own shell. Use only the workers your local exercise needs. Stopped targets appear as down.

| Port | Worker module and argument |
| --- | --- |
| 9101 | `app.workers.outbox_relay` |
| 9102 | `app.workers.order_event_worker notifications` |
| 9103 | `app.workers.order_event_worker analytics` |
| 9104 | `app.workers.order_event_worker delivery-assignment` |
| 9105 | `app.workers.delivery_assignment_worker` |

For example, set `$env:DISPATCH_WORKER_METRICS_PORT = '9101'` and run `.\.venv\Scripts\python.exe -m app.workers.outbox_relay`. Prometheus is at `http://127.0.0.1:59090`. Grafana is at `http://127.0.0.1:53000`. Sign in as `admin` with the corresponding local password file and open **Dispatch Overview**. Containers scrape Windows host processes through Docker Desktop's `host.docker.internal`. The host listeners and published dashboard ports stay on loopback. Keep the scrape token private.

Each process exposes its own counters, histograms and local gauges. Sum rates and in-progress connections across instances. Use one designated database snapshot collector for durable backlog and job totals. Kafka lag uses the broker end and committed group offsets, sampled every five seconds. For one deployed topic and group per role, take the maximum by role and partition before summing lag. Keep a separate port and scrape target for each process rather than starting multiple Uvicorn workers on the same metrics port. The dashboard covers application metrics and does not require separate PostgreSQL, Redis, or Kafka exporters. [Prometheus scrape configuration](https://prometheus.io/docs/prometheus/latest/configuration/configuration/) · [Grafana provisioning](https://grafana.com/docs/grafana/latest/administration/provisioning/)

See [Phase 7 experiments](../experiments/results/phase_7/README.md) for reproducible HTTP, assignment, and tracking workloads, and the scrape verification command.

## Integration tests

For the full suite, start PostgreSQL and Redis, apply the migrations in an isolated test database, and start an authenticated-capable Uvicorn server against that database. In a second PowerShell window at the repository root, select the same test database and run discovery. Tests create role-linked accounts and exercise the normal authorization dependencies.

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

Run those suites against the isolated test database. They use short-lived database locks and temporary constraints to force failures and verify rollback. They clean up their fixtures afterward.

For the cache tests, start both Compose services and load the PostgreSQL settings in PowerShell.

```powershell
.\.venv\Scripts\python.exe -m unittest -v tests.test_cache tests.test_stampede
```

The cache suite uses Redis database `15` by default and cleans up its fixture keys. Use `DISPATCH_TEST_REDIS_URL` to point it at a different dedicated test database.

The rate-limit suite enables the limiter for its own requests. Run it with `.\.venv\Scripts\python.exe -m unittest -v tests.test_rate_limit`. It uses Redis database `11` by default. Override it with `DISPATCH_TEST_RATE_LIMIT_REDIS_URL` to use a different dedicated test database.

See the [checkpoint log](PROGRESS.md) for regression history and links to experiment results.

## Benchmark

Start the benchmark server in the PowerShell window with the database environment loaded. Run the client command in a second window from the project directory.

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8015 --workers 1 --loop asyncio:SelectorEventLoop --http h11 --no-access-log --no-proxy-headers
```

```powershell
.\.venv\Scripts\python.exe -m experiments.benchmark_api --port 8015
```

The client rotates through the restaurant list, restaurant `1`, and its menu. Each concurrency level uses one warm-up and three measured trials with persistent HTTP connections. The client and server share one machine and use the small seeded database. These measurements describe local behavior under that workload.

Checkpoint 1.5 measured 234.71 synchronous and 348.08 asynchronous requests per second at 100 clients, with zero errors in both runs. At 50 clients, async throughput rose and p95 increased from 356.99 ms to 360.72 ms. See the [benchmark results and trial ranges](PROGRESS.md#checkpoint-15--asynchronous-database-access-and-benchmarking).

The stampede benchmark starts the application in-process. Run it from the root with both services running and the PostgreSQL settings loaded. Use an unused report filename to preserve earlier samples.

```powershell
$env:REDIS_URL = 'redis://127.0.0.1:56379/13'
$env:REDIS_CACHE_TTL_SECONDS = '60'
$env:REDIS_CACHE_TTL_JITTER_SECONDS = '0'
.\.venv\Scripts\python.exe -m experiments.benchmark_stampede --label protected --output experiments/results/stampede-local.json
```

The repository refactor passed all 71 tests before and after the move. The live OpenAPI document matched across all 14 operations, all eight HTTP tests passed during a Redis outage, and row snapshots matched across all ten PostgreSQL tables. Both relocated benchmarks ran successfully. [Refactor verification](PROGRESS.md#repository-organization-and-readability-refactor)

See [project progress](PROGRESS.md) for verified results and [project instructions](../AGENTS.md) for the roadmap and checkpoint boundaries.
