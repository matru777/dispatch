# Checkpoints 3.4B and 3.4C verification

## Method

- **Repeated misses.** The same in-process FastAPI probe ran before and after the change. It sent 20 sequential detail requests and 20 sequential menu requests for the same nonexistent ID. Each key started cold in Redis database 13. A spy counted calls to the real PostgreSQL retrieval function, and the probe checked both the status and body of every `404`.
- **Concurrent misses.** `tests/test_cache.py` sends 24 detail requests and 24 menu requests together through HTTPX's ASGI transport. Each real PostgreSQL loader has a 250 ms async delay to let the requests overlap. The test checks the number of loader calls, the responses, and the stored marker for each key.
- **Recovery and jitter.** The cache tests use Redis database 15 and temporary PostgreSQL fixtures. A three-second negative entry is populated before a restaurant is inserted, then the test waits for expiry and checks the detail and empty-menu responses. A separate test samples Redis `TTL` immediately after writing 40 positive keys with base TTL 60 and jitter 10. It also checks the independent negative TTL and forces a minimum-expiration case.
- **Regressions.** Uvicorn serves the restaurant integration suite over loopback. The suite also runs with the Redis container stopped while Uvicorn is running. The other suites exercise PostgreSQL and Redis through in-process requests. PostgreSQL table snapshots are compared after fixture cleanup.

The retrieval counts cover one repeated ID and a controlled burst. The TTL histogram is a single random sample. These checks do not measure production throughput or provide a freshness guarantee. Negative entries can hide newly created data until expiry, and lease expiry or wait-budget fallback can still produce duplicate retrievals.

```powershell
.\.venv\Scripts\python.exe -m unittest -v tests.test_cache tests.test_stampede
```

## Observed results

| Case | HTTP results | PostgreSQL retrievals before | PostgreSQL retrievals after |
| --- | --- | ---: | ---: |
| 20 sequential missing detail requests | 20 × `404` in each run | 20 | 1 |
| 20 sequential missing menu requests | 20 × `404` in each run | 20 | 1 |
| 24 concurrent detail and 24 concurrent menu requests | 48 × `404` | — | 1 per key |

The sequential cases reduced PostgreSQL retrievals by 95%. The recovery test observed a negative TTL of `3`, then `-2` after expiry. The new restaurant and its empty menu both returned `200` afterward. PostgreSQL exceptions left the response key unwritten.

The 40 positive TTL samples ranged from 50 to 70 seconds across 19 distinct values. The independent negative entry returned `TTL 10` while positive jitter was enabled. The forced lower-bound case stored a positive one-second TTL.

```text
seconds: count
50: 2   51: 2   53: 2   54: 4   55: 1   56: 2   57: 1
58: 2   59: 1   60: 1   61: 1   62: 1   63: 2   65: 3
66: 2   67: 2   68: 4   69: 1   70: 6
```

All 71 tests passed, including the 67 existing cases and four new cases. The previous nonexistent-restaurant test was updated to assert the new cache contract. Eight Uvicorn tests took 0.789 seconds with Redis running and 6.389 seconds with Redis stopped. The remaining 63 tests took 46.243 seconds, including the invalidation suite. Logs confirmed Redis read timeouts during the outage, and both services were healthy afterward. All ten PostgreSQL table snapshots matched, including 1,200 total demo stock units. PostgreSQL kept its container ID and startup time, and `pip check` passed.
