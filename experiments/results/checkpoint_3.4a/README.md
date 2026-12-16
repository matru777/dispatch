# Checkpoint 3.4A cache stampede benchmark

## Method

The same [benchmark harness](../../benchmark_stampede.py) ran before and after the cache change. Both runs used Redis 8.12.2, PostgreSQL 17.11, one local FastAPI process with HTTPX’s in-process ASGI transport, the existing PostgreSQL pool of 2–10 connections, and a 60-second cache TTL. An isolated restaurant with one menu item supplied the request data. The harness used Redis database 13 and cleaned up its temporary keys and PostgreSQL rows.

Each variant ran one 10-request warm-up and three measured bursts of 100 concurrent `GET /restaurants/{id}/menu` requests. The harness cleared the fixture key before each measured burst. It added a 250 ms async delay before each call to the real PostgreSQL menu retrieval, then counted the calls that reached that retrieval. The delay makes cold requests overlap and releases the event loop before the query acquires a database connection.

Throughput is successful responses divided by batch wall time. Latency is measured from each client call through response receipt, with nearest-rank p95. The harness checks the HTTP status and expected response payload. Raw records include every request’s status, latency, and validation result, plus the warm-up and each batch’s retrieval count.

These runs measure an in-process cold burst with synthetic delay on one workstation. They include client scheduling, Redis polling, and database work, and exclude HTTP socket transport and production network conditions. Independent Redis clients were tested separately.

Run the protected workload below from the project root with PostgreSQL settings loaded and both Compose services running. The historical baseline used the Checkpoint 3.3 cache implementation. The `--label` option labels the output, and the loaded application determines the caching behavior. Choose an unused output filename when repeating a run.

```powershell
$env:REDIS_URL = 'redis://127.0.0.1:56379/13'
$env:REDIS_CACHE_TTL_SECONDS = '60'
$env:REDIS_CACHE_TTL_JITTER_SECONDS = '0'
.\.venv\Scripts\python.exe -m experiments.benchmark_stampede --label protected --output experiments/results/stampede-local.json
```

## Recorded runs

| Variant | Trial | PostgreSQL retrievals | Successful req/s | Median (ms) | p95 (ms) | Errors |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Cache-aside baseline | 1 | 100 | 67.19 | 867.01 | 1283.99 | 0 |
| Cache-aside baseline | 2 | 100 | 130.59 | 564.85 | 688.76 | 0 |
| Cache-aside baseline | 3 | 100 | 98.59 | 704.04 | 922.19 | 0 |
| With stampede protection | 1 | 1 | 74.22 | 938.81 | 1308.04 | 0 |
| With stampede protection | 2 | 1 | 108.55 | 663.67 | 861.18 | 0 |
| With stampede protection | 3 | 1 | 100.00 | 805.45 | 930.92 | 0 |

Raw samples and batch metrics are in [baseline.json](baseline.json) and [protected.json](protected.json).

## Combined results

Throughput uses the sum of the three measured burst durations. Median and p95 are calculated from the 300 pooled request samples per variant.

| Variant | PostgreSQL retrievals | Successful req/s | Median (ms) | p95 (ms) | Errors |
| --- | ---: | ---: | ---: | ---: | ---: |
| Cache-aside baseline | 300 | 91.79 | 685.96 | 1136.58 | 0 |
| With stampede protection | 3 | 91.78 | 754.01 | 1182.10 | 0 |

In this workload the lock reduced PostgreSQL retrievals by 99%. Combined throughput was effectively unchanged, and the measured median and p95 rose. The excluded 10-request warm-up performed ten retrievals on the baseline and one with protection.

The 59 existing tests and eight new lock tests passed. The lock tests verified independent Redis client coordination, concurrent population for different keys, cache recheck after acquisition, abandoned-lock expiry, ownership-aware release, loader failures, bounded fallback, and an unreachable Redis endpoint. The eight lock tests also passed after correcting async fixture cleanup. PostgreSQL row snapshots matched before and after protected verification, with 1,200 total stock units.
