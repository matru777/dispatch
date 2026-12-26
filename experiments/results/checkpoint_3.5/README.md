# Checkpoint 3.5 token bucket benchmark

Ran on the local Windows workstation with Python 3.12.8, Redis 8.12.2 and PostgreSQL 17.11. The harness used HTTPX's in-process ASGI transport and real Redis in database 12. It warmed `GET /restaurants` with up to 10 requests on a separate IP. Each measured trial used a fresh synthetic connection IP, with three waves of 100 concurrently scheduled requests and a 250 ms pause between completed waves. The bucket started with 30 tokens and refilled at 10 tokens per second. The harness removed its bucket keys after each trial.

From the repository root with both Compose services running and the PostgreSQL settings loaded, run the following in PowerShell. Pick a new output name on reruns.

```powershell
$env:REDIS_URL = 'redis://127.0.0.1:56379/12'
$env:REDIS_RATE_LIMIT_ENABLED = 'true'
$env:REDIS_RATE_LIMIT_CAPACITY = '30'
$env:REDIS_RATE_LIMIT_REFILL_PER_SECOND = '10'
.\.venv\Scripts\python.exe -m experiments.benchmark_rate_limit --output experiments/results/checkpoint_3.5/local-repeat.json
```

## Refill accounting

The harness reads Redis time before the first wave and uses the bucket's final update timestamp to bound the time available for refill. The admission ceiling is the initial capacity plus the floor of that duration times the refill rate. The bound includes time when the bucket may already be full. Net credited refill is `admitted + final_balance - initial_capacity`. The harness checks that each trial fits inside one empty-to-full TTL, so a bucket cannot expire and reset during the measurement.

## Observed results

| Trial | Requests | Admitted | Rejected | Unexpected errors | Credited refill | Admission ceiling | Median latency (ms) | p95 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 300 | 41 | 259 | 0 | 11.93 | 46 | 189.06 | 613.75 |
| 2 | 300 | 43 | 257 | 0 | 13.92 | 43 | 160.92 | 338.16 |
| 3 | 300 | 43 | 257 | 0 | 13.01 | 43 | 141.99 | 267.04 |

The 900 requests produced 127 admissions and 773 rejections. In the three trials, 11, 13 and 13 admissions came after the initial 30 tokens were spent. Each trial stayed within its measured ceiling. Rejections counted toward the total only when they carried a positive integer `Retry-After`. Latency is client-observed from dispatch through response receipt, with a nearest-rank p95. The [raw results](raw.json) include every sample, Redis timing bounds and separate latency summaries for admitted and rejected responses.

These measurements include application scheduling and local Redis I/O. They exclude HTTP socket transport and describe one cached endpoint on one workstation. Two independent Uvicorn processes were checked separately for shared admission and forwarding-header behavior.
