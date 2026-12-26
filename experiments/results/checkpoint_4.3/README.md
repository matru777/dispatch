# Checkpoint 4.3 outbox outage and replay

This local verification used Python 3.12 on Windows, PostgreSQL 17, Redis 8, and the existing Kafka 4.1.2 broker. The test created a disposable PostgreSQL database and a three-partition Kafka topic. The business database and both existing Kafka topics were outside the experiment. The test database and topic were removed afterward.

## Procedure

1. Enable enqueueing in the test API, use a seeded menu item with sufficient stock, and keep both relay loops stopped. With Kafka healthy, submit one warm-up order, then time 20 sequential `POST /orders` calls through FastAPI's in-process TestClient. Every call must return `201`.
2. Stop only Kafka with `docker compose --profile kafka stop kafka`. Start a fresh application lifespan, run the same warm-up and 20-request batch, then close and reopen the application. Verify the pending event IDs stay the same and an outage order is readable. Start an outbox relay briefly to check that failed Kafka connections leave the rows pending.
3. Restore Kafka and run two `run_relay()` loops concurrently against the isolated topic. Each loop has its own PostgreSQL pool and idempotent Kafka producer. Check that the two loops drain the queue, the rows are marked, and each earlier order has one record in Kafka.
4. Place one more order. Start a separate relay process that waits for the actual broker acknowledgment, prints the event ID, and exits immediately with code 23 inside the publish callback. Confirm the PostgreSQL row is still pending. Restart delivery with a new producer and compare the Kafka copies by key, payload, partition and offset.

## Observations

| Measurement | Result |
| --- | ---: |
| Orders committed with Kafka stopped | 21 |
| Pending events after the outage batch | 42, including 21 from the Kafka-up phase |
| Pending events retained after API restart | 42 |
| Published and marked after Kafka recovered | 42 |
| Publications by each concurrent relay | 21 and 21 |
| Kafka records after crash replay | 44 for 43 event IDs |
| Duplicate locations | Partition 0, offsets 17 and 18 |

The interrupted attempt left the row with no publication timestamp and attempt count zero. The repeat sent the same original event ID, key, and payload. Idempotency was enabled in both producer sessions.

| Kafka state | Timed orders | Median | p95 |
| --- | ---: | ---: | ---: |
| Healthy | 20 | 151.42 ms | 280.87 ms |
| Stopped | 20 | 25.80 ms | 160.25 ms |

The [raw results](raw.json) contain individual client timings and the duplicate's details. p95 uses nearest rank. Timing includes application, PostgreSQL, and Redis work through in-process HTTP with no active relay, and excludes an HTTP socket hop. The two phases ran in a fixed order on one workstation. The latency difference does not establish an effect from stopping Kafka.
