# Local development

Run PowerShell commands from the repository root unless a section says otherwise. Use a disposable Compose project and database for tests and demos.

## Docker runtime

Copy [`.env.example`](../.env.example) to `.env.runtime` once. Set `POSTGRES_DB=dispatch_demo` for disposable data. Generate different values for `POSTGRES_PASSWORD` and `AUTH_JWT_SECRET`, running the Python command once per value. Keep the file private.

```powershell
if (-not (Test-Path .env.runtime)) { Copy-Item .env.example .env.runtime }
py -3.12 -c "import secrets; print(secrets.token_urlsafe(32))"
```

Set `DELIVERY_LOCATION_FRESHNESS_SECONDS=300` for a manual demo with time to switch roles. The default is 30 seconds. Keep the published HTTP port on loopback. Use `DISPATCH_HTTP_PORT` if port 8080 is occupied. When running multiple runtime projects, each needs a distinct edge subnet, gateway, API range, and proxy IP. See [.env.example](../.env.example).

```powershell
$runtime = @('-p', 'dispatch-local', '--env-file', '.env.runtime', '-f', 'compose.yaml', '-f', 'compose.runtime.yaml', '--profile', 'kafka')
docker compose @runtime up --build -d --wait --wait-timeout 120
docker compose @runtime ps -a
```

To start a second API, add `'--profile', 'balanced'` to `$runtime` before starting the stack. An existing `api-2` container may remain active when running without the profile, so stop the balanced stack first when switching to a single replica. Startup jobs apply the schema, seed the catalog, and create topics. Both startup jobs should exit successfully.

## Demo accounts

The fixture requires a disposable database with empty account and order tables. It prints temporary logins for customer, restaurant, rider, and admin roles. Keep the output local.

```powershell
Get-Content frontend/e2e/demo_data.py -Raw |
    docker compose @runtime exec -T -e DISPATCH_DEMO_DB=dispatch_demo api python -
```

Open [Dispatch](http://127.0.0.1:8080) in separate browser profiles for each role. Check out at **Tamarind & Co.**, mark the order READY, then confirm pickup and start the GPS simulation in the rider workspace. The customer can follow the delivery on the order page.

```powershell
docker compose @runtime logs --tail 50 api outbox assignment-jobs
docker compose @runtime restart assignment-jobs
docker compose @runtime stop
```

`stop` retains named volumes. Use the same Compose project and profile flags that started the services.

## Local observability

Create the ignored files if they are missing. Use the same scrape token on the API and workers.

```powershell
if (-not (Test-Path .observability-token)) {
    py -3.12 -c "from pathlib import Path; import secrets; Path('.observability-token').write_text(secrets.token_urlsafe(32))"
}
if (-not (Test-Path .observability-grafana-password)) {
    py -3.12 -c "from pathlib import Path; import secrets; Path('.observability-grafana-password').write_text(secrets.token_urlsafe(24))"
}
$env:DISPATCH_METRICS_TOKEN = (Get-Content .observability-token -Raw).Trim()
$monitor = $runtime + @('--profile', 'observability')
docker compose @monitor up -d --wait --wait-timeout 120
docker compose @monitor ps -a
```

Open [Prometheus targets](http://127.0.0.1:59090/targets) and [Dispatch Overview](http://127.0.0.1:53000/d/dispatch-overview/dispatch-overview). Grafana uses `admin` and the local password file. A single-API stack leaves the optional `api-2` target down. Stop the monitoring-enabled stack with `docker compose @monitor stop`.

### Host-based observability

When Uvicorn and the workers run on Windows, use the base `docker compose --profile observability up -d prometheus grafana` command with the normal `.env` set up. It scrapes the host through Docker Desktop. Start the API on ports `8010` and `8011` and enable `DISPATCH_METRICS_DB_SNAPSHOT=true` only for the first. Set `DISPATCH_WORKER_METRICS_PORT` per worker:

| Port | Worker |
| --- | --- |
| 9101 | Outbox relay |
| 9102 | Notifications |
| 9103 | Analytics |
| 9104 | Delivery assignment consumer |
| 9105 | Assignment jobs |

[Host benchmark and scrape verification](../experiments/results/README.md#infrastructure-failure-verification)

## Host development

### Local PostgreSQL

Use Python 3.12. Copy `.env.example` to `.env` once and fill in the PostgreSQL password. The base Compose file publishes PostgreSQL and Redis on loopback ports 55432 and 56379.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-kafka.txt
docker compose up -d --wait db redis
$pg = (docker compose config --format json | ConvertFrom-Json).services.db.environment
$env:POSTGRES_DB = $pg.POSTGRES_DB
$env:POSTGRES_USER = $pg.POSTGRES_USER
$env:POSTGRES_PASSWORD = $pg.POSTGRES_PASSWORD
.\.venv\Scripts\python.exe -m database.setup_db
```

### Local HTTP server

Load your PostgreSQL settings and JWT signing key into the API shell. Use the selector loop on Windows.

```powershell
$env:AUTH_JWT_SECRET = py -3.12 -c "import secrets; print(secrets.token_urlsafe(32))"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --loop asyncio:SelectorEventLoop --ws websockets-sansio --no-proxy-headers
```

[Swagger UI](http://127.0.0.1:8000/docs) shows the API request bodies. Reuse the same key when running another API process. [Vite setup](../frontend/README.md#start-locally)

### Authentication and local provisioning

Start Redis for password endpoints. Public customer signup uses `POST /auth/register`. Login uses `POST /auth/login`. Use an access token as a Bearer credential on protected API requests. These local setup commands prompt for passwords without recording them in shell history:

```powershell
.\.venv\Scripts\python.exe -m app.provision_account ADMIN admin@example.com
.\.venv\Scripts\python.exe -m app.provision_account RESTAURANT restaurant@example.com --record-id 1
.\.venv\Scripts\python.exe -m app.provision_account DELIVERY_PARTNER rider@example.com --record-id 1
```

Replace the record IDs with IDs in your development database. Run the same module inside the container with `docker compose @runtime exec api python -m app.provision_account --help`.

### Order events and workers

Start Kafka and run the following setup one time. The commands are safe to repeat.

```powershell
docker compose --profile kafka up -d --wait kafka
docker compose --profile kafka exec -T kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server kafka:29092 --create --if-not-exists --topic dispatch.order.events --partitions 3 --replication-factor 1
docker compose --profile kafka exec -T kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server kafka:29092 --create --if-not-exists --topic dispatch.order.events.dlq --partitions 1 --replication-factor 1
```

Set `KAFKA_ORDER_EVENTS_ENABLED=true` in the API shell before starting Uvicorn. For local tracking, also set `DELIVERY_TRACKING_ENABLED=true`. Run each worker in its own shell with the same PostgreSQL and Redis settings:

```powershell
.\.venv\Scripts\python.exe -m app.workers.outbox_relay
.\.venv\Scripts\python.exe -m app.workers.order_event_worker notifications
.\.venv\Scripts\python.exe -m app.workers.order_event_worker analytics
.\.venv\Scripts\python.exe -m app.workers.order_event_worker delivery-assignment
.\.venv\Scripts\python.exe -m app.workers.delivery_assignment_worker
```

Host Python connects to Kafka on `127.0.0.1:59092`. Containers use `kafka:29092`. Rebuild the Redis GEO index after losing its ephemeral data with `.\.venv\Scripts\python.exe -m app.workers.rebuild_delivery_geo`.

## Integration tests

Run the backend suite against a disposable PostgreSQL database with its schema and catalog applied. Start Redis and the host API against that database, then run:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -t . -v
```

The live HTTP tests expect port 8000 unless `DISPATCH_TEST_PORT` is set. Cache and rate limit tests use Redis logical databases 15 and 11 by default. Use a disposable Redis or set `DISPATCH_TEST_REDIS_URL` and `DISPATCH_TEST_RATE_LIMIT_REDIS_URL` for dedicated test databases.

[Frontend and browser tests](../frontend/README.md#tests-and-disposable-browser-demo) · [Benchmark reproduction](../experiments/results/README.md)

## Troubleshooting

- Check `docker compose @runtime ps -a`. The `migrate` and `kafka-topics` jobs should have exited with code 0 before API startup.
- For an address conflict, check the host port and the edge subnet. On Windows, `netsh interface ipv4 show excludedportrange protocol=tcp` shows system-reserved ports.
- Login depends on Redis. If assignment is pending, confirm that the relay, assignment consumer, and job worker are running and that an available rider has a fresh nearby location.
- Map tiles need internet access. The state timeline and latest location still come from Dispatch.

If Windows reserves Prometheus port 59090, an ignored override can publish it at another free loopback port such as 59210. Save this as `.env.prometheus.override.yaml` and add `'-f', '.env.prometheus.override.yaml'` to `$monitor` before running `up`. Use the same flags to stop it.

```yaml
services:
  prometheus:
    ports: !override
      - "127.0.0.1:59210:9090"
```
