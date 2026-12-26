"""Measure the real relay, Kafka consumer and job workers on disposable data."""

import asyncio
import json
import logging
import math
import os
import statistics
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from secrets import token_urlsafe
from time import perf_counter
from unittest.mock import patch
from uuid import uuid4

import httpx2
from aiokafka.admin import AIOKafkaAdminClient, NewTopic
from psycopg import AsyncConnection, sql
from psycopg_pool import AsyncConnectionPool

from app.core import delivery_geo
from app.core.db import connect, connection_options
from app.core.order_events import kafka_bootstrap_servers
from app.core.redis_client import create_redis_client
from app.main import app
from app.services.delivery_assignment_jobs import claim_job
from app.workers.delivery_assignment_worker import run_assignment_worker
from app.workers.order_event_worker import run_worker
from app.workers.outbox_relay import run_relay
from database.setup_db import setup_database
from experiments.auth_fixture import disposable_account_headers


async def fetch(statement, parameters=None):
    async with await AsyncConnection.connect(**connection_options()) as connection:
        cursor = await connection.execute(statement, parameters)
        return await cursor.fetchall()


async def wait_for_rows(statement, parameters, enough):
    async with asyncio.timeout(40):
        while True:
            rows = await fetch(statement, parameters)
            if enough(rows):
                return rows
            await asyncio.sleep(0.05)


@asynccontextmanager
async def running(*workers):
    stop = asyncio.Event()
    async with asyncio.TaskGroup() as tasks:
        for worker in workers:
            tasks.create_task(worker(stop))
        try:
            yield
        finally:
            stop.set()


async def seed(order_count):
    async with await AsyncConnection.connect(**connection_options()) as connection:
        customer = await connection.execute("SELECT id FROM customers ORDER BY id LIMIT 1")
        (customer_id,) = await customer.fetchone()
        restaurant = await connection.execute(
            "INSERT INTO restaurants (name, cuisine, latitude, longitude) VALUES ('Benchmark', 'Indian', 12, 77) RETURNING id"
        )
        (restaurant_id,) = await restaurant.fetchone()
        orders = await connection.execute(
            """
            INSERT INTO orders (customer_id, restaurant_id, status, total_price_paise)
            SELECT %s, %s, 'PREPARING', 10000
            FROM generate_series(1, %s)
            RETURNING id
            """,
            (customer_id, restaurant_id, order_count),
        )
        return [row[0] for row in await orders.fetchall()]


async def seed_partners(count):
    async with await AsyncConnection.connect(**connection_options()) as connection:
        rows = await connection.execute(
            """
            INSERT INTO delivery_partners
                (name, availability, latitude, longitude, location_updated_at, location_version)
            SELECT 'Benchmark courier', 'AVAILABLE', 12 + i * 0.0001, 77, clock_timestamp(), 1
            FROM generate_series(1, %s) AS grid(i)
            RETURNING id, location_version, latitude, longitude
            """,
            (count,),
        )
        locations = await rows.fetchall()
    async with create_redis_client() as redis:
        for location in locations:
            assert await delivery_geo.index_location(redis, *location)


async def set_ready(client, order_id):
    response = await client.patch(f"/orders/{order_id}/status", json={
        "expected_status": "PREPARING", "status": "READY",
    })
    assert response.status_code == 200, response.text


async def assignment_times(order_ids):
    rows = await wait_for_rows(
        """
        SELECT assignment.order_id, assignment.partner_id,
               EXTRACT(epoch FROM assignment.assigned_at - history.changed_at) * 1000,
               job.attempts
        FROM delivery_assignments AS assignment
        JOIN delivery_assignment_jobs AS job ON job.order_id = assignment.order_id
        JOIN order_status_history AS history
          ON history.order_id = assignment.order_id AND history.status = 'READY'
        WHERE assignment.order_id = ANY(%s) AND job.state = 'COMPLETED'
        ORDER BY assignment.order_id
        """,
        (order_ids,),
        lambda rows: len(rows) == len(order_ids),
    )
    assert len({partner_id for _, partner_id, _, _ in rows}) == len(order_ids)
    return [
        {"order_id": order_id, "partner_id": partner, "milliseconds": float(ms), "attempts": attempts}
        for order_id, partner, ms, attempts in rows
    ]


def summarize(samples, elapsed):
    times = sorted(sample["milliseconds"] for sample in samples)
    return {
        "count": len(times), "median_ms": statistics.median(times),
        "p95_ms": times[math.ceil(0.95 * len(times)) - 1],
        "p99_ms": times[math.ceil(0.99 * len(times)) - 1],
        "seconds": elapsed, "completed_per_second": len(times) / elapsed,
        "unexpected_error_rate": 0.0, "samples": samples,
    }


async def crash_after_claim():
    async with AsyncConnectionPool(kwargs=connection_options(), min_size=1, max_size=1, open=False) as pool:
        assert await claim_job(pool, lease_seconds=2) is not None
    os._exit(23)


async def recover_after_crash(order_id, control_database, target_database):
    # Psycopg's Windows selector loop does not support asyncio subprocesses.
    child = await asyncio.to_thread(
        subprocess.run, [sys.executable, "-m", __spec__.name, "--claim-and-crash"], timeout=10,
    )
    assert child.returncode == 23
    assert await fetch("SELECT state, attempts FROM delivery_assignment_jobs WHERE order_id = %s", (order_id,)) == [
        ("PROCESSING", 1),
    ]

    async with await AsyncConnection.connect(
        **{**connection_options(), "dbname": control_database}, autocommit=True,
    ) as control:
        database = sql.Identifier(target_database)
        await control.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS false").format(database))
        try:
            async with running(run_assignment_worker):
                # Leave the worker enough time for a real unsuccessful pool checkout.
                await asyncio.sleep(2.5)
                await control.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS true").format(database))
                [sample] = await assignment_times([order_id])
        finally:
            await control.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS true").format(database))
    assert sample["attempts"] == 2
    return sample


async def measure(source, dlq, group, control_database, target_database):
    orders = await seed(34)
    [(restaurant_id,)] = await fetch("SELECT restaurant_id FROM orders WHERE id = %s", (orders[0],))
    credentials = disposable_account_headers("RESTAURANT", restaurant_id)
    outage, recovery, *timed = orders
    await seed_partners(len(orders))

    async def relay(stop):
        await run_relay(stop, source)

    async def consume(stop):
        await run_worker("delivery-assignment", source, group, dlq, stop)

    async with app.router.lifespan_context(app), httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://testserver", headers=credentials,
    ) as client:
        with patch.dict(os.environ, {"KAFKA_BOOTSTRAP_SERVERS": "127.0.0.1:1"}):
            async with running(relay):
                await set_ready(client, outage)
                await asyncio.sleep(1.0)
                assert await fetch("SELECT published_at FROM outbox_events WHERE order_id = %s", (outage,)) == [(None,)]

        async with running(relay, consume):
            # Without an assignment worker, consumer commits simply stage durable work.
            await set_ready(client, recovery)
            await wait_for_rows(
                "SELECT state FROM delivery_assignment_jobs WHERE order_id = ANY(%s)",
                ([outage, recovery],), lambda rows: rows == [("PENDING",), ("PENDING",)],
            )
            async with running(run_assignment_worker):
                await assignment_times([outage, recovery])
            # Isolate the controlled crash from all other due work.
            crash_order = timed.pop(0)
            await set_ready(client, crash_order)
            await wait_for_rows(
                "SELECT state FROM delivery_assignment_jobs WHERE order_id = %s",
                (crash_order,), lambda rows: rows == [("PENDING",)],
            )
            recovered = await recover_after_crash(crash_order, control_database, target_database)

            async with running(run_assignment_worker, run_assignment_worker):
                normal = []
                started = perf_counter()
                for order_id in timed[:7]:
                    await set_ready(client, order_id)
                    normal.extend(await assignment_times([order_id]))
                normal_elapsed = perf_counter() - started

                concurrent = timed[7:]
                started = perf_counter()
                await asyncio.gather(*(set_ready(client, order_id) for order_id in concurrent))
                parallel = await assignment_times(concurrent)
                parallel_elapsed = perf_counter() - started

    [counts] = await fetch(
        """
        SELECT COUNT(*), COUNT(DISTINCT partner_id)
        FROM delivery_assignments
        WHERE completed_at IS NULL
        """
    )
    assert counts == (len(orders), len(orders))
    return {
        "sequential": summarize(normal, normal_elapsed), "concurrent": summarize(parallel, parallel_elapsed),
        "active_assignments": counts[0], "duplicate_active_assignments": counts[0] - counts[1],
        "broker_unreachable_then_recovered": True, "kafka_recovery_order": outage,
        "crash_and_database_recovery": recovered, "worker_loops_in_timed_phases": 2,
    }


async def verify():
    suffix = uuid4().hex[:12]
    source, dlq = f"dispatch.assignment.verify.{suffix}", f"dispatch.assignment.verify.{suffix}.dlq"
    group = f"dispatch.assignment.verify.{suffix}"
    database = f"dispatch_assignment_verify_{suffix}"
    control_database = connection_options()["dbname"]
    async with await AsyncConnection.connect(**connection_options(), autocommit=True) as control:
        await control.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
        try:
            admin = AIOKafkaAdminClient(bootstrap_servers=kafka_bootstrap_servers(), request_timeout_ms=5000)
            try:
                await admin.start()
                await admin.create_topics([NewTopic(source, 3, 1), NewTopic(dlq, 1, 1)])
                try:
                    with patch.dict(os.environ, {
                        "POSTGRES_DB": database, "KAFKA_ORDER_EVENTS_ENABLED": "true",
                        "DELIVERY_LOCATION_FRESHNESS_SECONDS": "120", "REDIS_RATE_LIMIT_ENABLED": "false",
                        "AUTH_JWT_SECRET": token_urlsafe(32), "DISPATCH_ENV": "local",
                    }), patch.multiple(delivery_geo, GEO_KEY=f"verify:geo:{suffix}", VERSION_KEY=f"verify:versions:{suffix}"):
                        setup_database()
                        try:
                            return await measure(source, dlq, group, control_database, database)
                        finally:
                            async with create_redis_client() as redis:
                                await redis.delete(delivery_geo.GEO_KEY, delivery_geo.VERSION_KEY)
                finally:
                    await admin.delete_topics([source, dlq])
                    removed = await asyncio.to_thread(subprocess.run, [
                        "docker", "compose", "--profile", "kafka", "exec", "-T", "kafka",
                        "/opt/kafka/bin/kafka-consumer-groups.sh", "--bootstrap-server", "kafka:29092",
                        "--delete", "--group", group,
                    ], capture_output=True, text=True, timeout=20)
                    if removed.returncode:
                        logging.warning("Could not delete disposable Kafka group %s: %s", group, removed.stderr.strip())
            finally:
                await admin.close()
        finally:
            await control.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(database)))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        if len(sys.argv) > 1 and sys.argv[1] == "--claim-and-crash":
            runner.run(crash_after_claim())
        result = runner.run(verify())
    if len(sys.argv) > 1:
        output = Path(sys.argv[1])
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        name: {key: value for key, value in stats.items() if key != "samples"} if name in {"sequential", "concurrent"} else stats
        for name, stats in result.items()
    }, indent=2))
