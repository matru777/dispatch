# Checkpoint 2.5 cart and payment concurrency

## Method

Tests send pairs of requests through HTTPX’s in-process ASGI transport into FastAPI, which uses its normal async Psycopg pool and PostgreSQL 17.11 at `READ COMMITTED`. A direct database connection holds the customer cart row for checkout and edit races, the customer row for first-cart creation, or the order row for a paid cancellation race. Tests confirm in `pg_stat_activity` that both pooled sessions are waiting on locks before releasing the blocker.

Timing starts just before the blocker commits and ends when both responses return. It excludes fixture setup, time deliberately spent holding the lock, and result checks. Each scenario uses isolated customer, menu, and order fixtures. These trials check correctness under contention on one workstation.

```powershell
.\.venv\Scripts\python.exe -m unittest -v tests.test_carts
```

## Observed results

Trial 1 ran with the full suite. Trials 2 and 3 reran the five named concurrency cases in `CartIntegrationTests`.

| Concurrent requests | HTTP statuses in request order, every trial | Trial 1 (s) | Trial 2 (s) | Trial 3 (s) | Committed result, every trial |
| --- | --- | ---: | ---: | ---: | --- |
| Two first adds | `200`, `200` | 0.045 | 0.043 | 0.048 | One persistent cart, quantity 5, unchanged stock |
| Two adds to an existing cart | `200`, `200` | 0.028 | 0.026 | 0.059 | Both additions applied, final quantity 6, unchanged stock |
| Checkout and an add | `201`, `200` | 0.053 | 0.068 | 0.090 | One unit purchased, one retained in the cart, stock `[19, 20]` |
| Two checkouts | `201`, `409` | 0.048 | 0.048 | 0.035 | One order, one payment, two units purchased, cart empty |
| Two paid cancellations | `200`, `409` | 0.035 | 0.032 | 0.028 | One 25,000-paise refund, stock restored to `[20, 20]` |

No unexpected HTTP responses, timeouts, or deadlocks occurred in the 15 final races. Checkout happened to win the mixed checkout-and-add race each time. The test also accepts the other valid outcome, in which the checkout buys both units and the cart ends empty.

## Rollback and regression checks

- A simulated decline returned `402` and persisted one `DECLINED` payment attempt for 25,000 paise. The cart, stock, and order list stayed the same.
- An inventory shortage on the second item rolled back the first deduction. A forced constraint failure at the final cart clear rolled back the order, order items, initial history, simulated payment, and inventory deductions, and restored the original cart contents. The test confirmed the shared order writer ran before the forced failure.
- A forced history-insert failure during paid cancellation rolled back the cancellation, stock restoration, and refund. A legacy-style unpaid order still cancelled and restored stock without another refund.
- All 46 integration tests passed, including the 34 existing tests. The 8 Uvicorn tests took 0.367 seconds and the remaining 38 tests took 20.518 seconds. The two targeted suites took 2.467 and 2.585 seconds including setup and cleanup.
- Two schema setup runs preserved the prior rows. After cleanup, all ten table snapshots matched their pre-test values. The database retained 3 demo customers, 10 restaurants, 60 menu items, and 1,200 total stock units with zero test cart, payment, refund, or order rows. `experiments/check_db.py` and `pip check` passed.
