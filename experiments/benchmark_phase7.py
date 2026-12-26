"""Authenticated HTTP benchmark on disposable data, using the real Uvicorn server."""

import argparse
import asyncio
import json
import math
import os
import platform
import statistics
from collections import Counter
from pathlib import Path
from secrets import token_urlsafe
from time import perf_counter
from unittest.mock import patch
from uuid import uuid4

import httpx2
from psycopg import sql

from app.core.cache import menu_cache_key
from app.core.db import connect
from app.core.redis_client import create_redis_client
from database.setup_db import setup_database
from experiments.auth_fixture import disposable_account_headers
from experiments.verify_delivery_tracking import server


STOCK = 12
BURST = 60


def result(samples, elapsed, expected):
    counts = Counter(status for status, _ in samples)
    times = sorted(ms for _, ms in samples)
    return {
        "requests": len(samples), "seconds": elapsed, "requests_per_second": len(samples) / elapsed,
        "median_ms": statistics.median(times),
        "p95_ms": times[math.ceil(0.95 * len(times)) - 1],
        "p99_ms": times[math.ceil(0.99 * len(times)) - 1],
        "response_error_rate": sum(count for status, count in counts.items() if status >= 400 or status == 0) / len(samples),
        "unexpected_error_rate": sum(count for status, count in counts.items() if status not in expected) / len(samples),
        "status_counts": dict(counts), "samples_status_ms": samples,
    }


async def request(client, method, url, **kwargs):
    started = perf_counter()
    try:
        response = await client.request(method, url, **kwargs)
        status = response.status_code
    except httpx2.TransportError:
        status = 0
    return status, (perf_counter() - started) * 1000


async def sustained(client, base, restaurant, concurrency, seconds):
    paths = (f"{base}/restaurants/{restaurant}", f"{base}/restaurants/{restaurant}/menu")
    for path in paths:
        assert (await client.get(path)).status_code == 200
    start = perf_counter()
    deadline = start + seconds

    async def run(index):
        rows = []
        while perf_counter() < deadline:
            rows.append(await request(client, "GET", paths[index % 2]))
            index += 1
        return rows

    groups = await asyncio.gather(*(run(index) for index in range(concurrency)))
    return result([sample for group in groups for sample in group], perf_counter() - start, {200})


def seed():
    restaurant = 2**61 + uuid4().int % 2**59
    with connect() as connection:
        (customer,) = connection.execute("SELECT MIN(id) FROM customers").fetchone()
        connection.execute(
            "INSERT INTO restaurants (id, name, cuisine) OVERRIDING SYSTEM VALUE VALUES (%s, 'Load fixture', 'Indian')",
            (restaurant,),
        )
        (item,) = connection.execute(
            """
            INSERT INTO menu_items (restaurant_id, name, price_paise, stock)
            VALUES (%s, 'Benchmark meal', 10000, %s) RETURNING id
            """,
            (restaurant, STOCK),
        ).fetchone()
    return restaurant, item, disposable_account_headers("CUSTOMER", customer)


async def measure(seconds, concurrency, restaurant, item, credentials):
    limits = httpx2.Limits(max_connections=max(BURST, concurrency), max_keepalive_connections=max(BURST, concurrency))
    payload = {"restaurant_id": restaurant, "items": [{"menu_item_id": item, "quantity": 1}]}
    async with httpx2.AsyncClient(headers=credentials, limits=limits, timeout=15, trust_env=False) as client:
        async with server() as (cached, _):
            warm = await sustained(client, cached, restaurant, concurrency, seconds)
            started = perf_counter()
            burst = await asyncio.gather(*(
                request(client, "POST", f"{cached}/orders", json=payload,
                        headers={"Idempotency-Key": f"burst-{index}"}) for index in range(BURST)
            ))
            orders = result(burst, perf_counter() - started, {201, 409})
            assert orders["status_counts"] == {201: STOCK, 409: BURST - STOCK}, orders["status_counts"]
        async with server(REDIS_URL="disabled://cache") as (uncached, _):
            cold = await sustained(client, uncached, restaurant, concurrency, seconds)
        with connect() as connection:
            (ordered,) = connection.execute(
                "SELECT COUNT(*) FROM orders WHERE restaurant_id = %s", (restaurant,),
            ).fetchone()
            (remaining,) = connection.execute("SELECT stock FROM menu_items WHERE id = %s", (item,)).fetchone()
            assert (ordered, remaining) == (STOCK, 0)
            connection.execute("UPDATE menu_items SET stock = 1 WHERE id = %s", (item,))

        async with server(REDIS_URL="redis://127.0.0.1:1/0") as (outage, _):
            base_path = f"{outage}/restaurants/{restaurant}/menu"
            assert (await client.get(base_path)).status_code == 200
            assert (await client.post(f"{outage}/orders", json=payload)).status_code == 201
            credential_response = await client.post(f"{outage}/auth/login", json={
                "email": "unavailable@example.com", "password": "not-logged",
            })
            assert credential_response.status_code == 503

    assert warm["unexpected_error_rate"] == cold["unexpected_error_rate"] == 0
    return {
        "platform": platform.platform(), "cpu_logical": os.cpu_count(), "python": platform.python_version(),
        "concurrency": concurrency, "sustained_seconds_per_path": seconds, "available_stock": STOCK,
        "warm_reads": warm, "uncached_reads": cold, "order_burst": orders,
        "inventory": {"committed_orders": ordered, "remaining_stock": remaining},
        "redis_outage": {"read": 200, "existing_token_order": 201, "login": 503},
    }


async def benchmark(seconds, concurrency):
    database = f"dispatch_phase7_load_{uuid4().hex[:12]}"
    with connect() as control:
        control.autocommit = True
        control.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
        try:
            with patch.dict(os.environ, {
                "POSTGRES_DB": database, "AUTH_JWT_SECRET": token_urlsafe(32), "DISPATCH_ENV": "local",
                "KAFKA_ORDER_EVENTS_ENABLED": "false", "REDIS_RATE_LIMIT_ENABLED": "false",
                "DELIVERY_TRACKING_ENABLED": "false",
            }):
                setup_database()
                restaurant, item, credentials = seed()
                try:
                    return await measure(seconds, concurrency, restaurant, item, credentials)
                finally:
                    async with create_redis_client() as redis:
                        await redis.delete(f"dispatch:restaurants:{restaurant}", menu_cache_key(restaurant))
        finally:
            control.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(database)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=float, default=5)
    parser.add_argument("--concurrency", type=int, default=12)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.seconds <= 0 or args.concurrency <= 0:
        parser.error("positive duration and concurrency required")
    report = asyncio.run(benchmark(args.seconds, args.concurrency), loop_factory=asyncio.SelectorEventLoop)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        key: {k: v for k, v in value.items() if k != "samples_status_ms"} if isinstance(value, dict) else value
        for key, value in report.items()
    }, indent=2))
