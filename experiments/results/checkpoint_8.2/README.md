# Checkpoint 8.2 runtime verification

The tests ran against disposable Compose projects on Windows with Docker Engine 28.5.1 and Docker Compose 2.40.2. PostgreSQL, Kafka, and the application ran in Linux containers. The balanced stack with observability used approximately 828 MiB of container memory in one idle snapshot, excluding the Docker VM and host Chrome. The backend and frontend images reported 173.7 MB and 63.3 MB, respectively. These are local observations.

## Reproduce

1. Use the [runtime startup instructions](../../../README.md#containerized-dispatch). Set `POSTGRES_DB=dispatch82` in a dedicated env file and use a disposable project name prefixed with `dispatch82`. Keep the balanced profile enabled. For this exercise set location freshness to 300 seconds. Use fresh Redis state.
2. [Provision disposable accounts and run the browser test](../../../frontend/README.md#tests-and-disposable-browser-demo) using the runtime URL and database name. The browser audit starts with an empty order table.
3. From the repository root, run the probes once against that project. They add test orders, use temporary menu stock, and stop and restart services.

```powershell
..venvScriptspython.exe -m experiments.verify_container_runtime --project dispatch82verify --env-file .env.runtime --accounts frontend/.demo/container-accounts.json --url http://127.0.0.1:8080
..venvScriptspython.exe -m experiments.verify_container_runtime --project dispatch82verify --env-file .env.runtime --url http://127.0.0.1:8080 --rate-only
```

## Observed results

| Check | Result |
| --- | --- |
| Load balancing and JWT | Eight authenticated admin reads used one token across both replicas. The final browser test captured a WebSocket on `172.30.80.9:8000` and location writes on both `.8` and `.9`. |
| Browser delivery | Chrome passed all four interfaces and cross-customer isolation. Playwright reported 15.6 seconds for the test and 23.0 seconds total. PostgreSQL showed `DELIVERED`, a completed assignment and job, the rider `AVAILABLE`, location version 3, and six acknowledged outbox events. |
| Shared rate limiting | A four-token bucket with a refill rate of 0.01 token/s admitted 4 and rejected 8 simultaneous requests across two replicas. Each request supplied a different forwarding header. Rejections included `Retry-After`. |
| Inventory and idempotency | A 12-way burst against three units returned 3 HTTP `201` and 9 HTTP `409`, with stock zero. Eight simultaneous uses of a single idempotency key returned the same order. The database recorded one outbox event and deducted two units once. |
| Assignment and restart | Six requests competing for one eligible rider returned one `201` and five `409`. No duplicate active partner was found. After the job worker restarted, it completed a queued assignment when the rider became available. |
| Kafka and Redis outages | With Kafka stopped, one committed order had one pending outbox row. It published after restart. With Redis stopped, both APIs served restaurant reads and an authenticated order committed. |
| Persistence and shutdown | After restarting PostgreSQL and Kafka, the database still contained seven orders totaling 159,500 paise. Per-partition Kafka end offsets stayed at 13, 11, and 0. All six stored browser order event payloads matched byte-for-byte across a broker restart. The browser project stopped and restarted in one-API mode, and its six health requests used one upstream. |
| Observability and privacy | Prometheus scraped 7 of 7 targets. One API exposed the shared database snapshot. Grafana loaded 16 panels and its datasource returned 7 for `sum(up)`. Cross-origin tracking and spoofing from an untrusted internal peer returned `403`. Nginx returned `404` for its metrics route. |

Both images built locally. All 151 backend tests passed on Windows in 82.482 seconds and in the Linux image in 49.717 seconds. The first Linux run inherited the browser demo's 300-second location freshness threshold and failed the stale-rider test. The passing rerun used the standard 30-second configuration. The Linux Kafka smoke test published and read three records. Lint, TypeScript, all three frontend unit tests and the production build passed.

GitHub Actions passed local actionlint validation. The workflow has not run on GitHub.
