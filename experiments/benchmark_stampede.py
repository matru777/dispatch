import argparse
import asyncio
import json
import logging
from math import ceil
from pathlib import Path
from statistics import median
from time import perf_counter
from unittest.mock import patch
from uuid import uuid4

import httpx2

from app.core.cache import logger, menu_cache_key
from app.core.db import connect
from app.main import app, lifespan
from app.services import restaurants


REQUESTS = 100
WARMUP_REQUESTS = 10
LOAD_DELAY = 0.250
TRIALS = 3


async def run_burst(client, path, expected_menu, requests):
    real_loader = restaurants.get_menu
    retrievals = 0

    async def delayed_loader(pool, restaurant_id):
        nonlocal retrievals
        await asyncio.sleep(LOAD_DELAY)
        retrievals += 1
        return await real_loader(pool, restaurant_id)

    async def request(number):
        started = perf_counter()
        response = await client.get(path)
        latency_ms = (perf_counter() - started) * 1_000
        valid = response.status_code == 200 and response.json() == expected_menu
        return {"request": number, "status": response.status_code, "latency_ms": latency_ms, "valid": valid}

    with patch.object(restaurants, "get_menu", new=delayed_loader):
        started = perf_counter()
        samples = await asyncio.gather(*(request(number) for number in range(1, requests + 1)))
        elapsed = perf_counter() - started

    latencies = sorted(sample["latency_ms"] for sample in samples)
    errors = sum(not sample["valid"] for sample in samples)
    return {
        "postgresql_retrievals": retrievals,
        "elapsed_seconds": elapsed,
        "throughput_requests_per_second": (requests - errors) / elapsed,
        "median_ms": median(latencies),
        "p95_ms": latencies[ceil(0.95 * requests) - 1],
        "errors": errors,
        "samples": samples,
    }


async def benchmark(label):
    with connect() as connection:
        postgres_version = connection.execute("SHOW server_version").fetchone()[0]
        restaurant_id = connection.execute(
            """
            INSERT INTO restaurants (name, cuisine)
            VALUES (%s, %s)
            RETURNING id
            """,
            (f"Stampede benchmark {uuid4().hex}", "Indian"),
        ).fetchone()[0]
        item_id = connection.execute(
            """
            INSERT INTO menu_items (restaurant_id, name, price_paise)
            VALUES (%s, %s, %s)
            RETURNING id
            """,
            (restaurant_id, "Benchmark menu item", 12000),
        ).fetchone()[0]
    expected_menu = [{
        "id": item_id,
        "restaurant_id": restaurant_id,
        "name": "Benchmark menu item",
        "price_paise": 12000,
        "is_available": True,
        "stock": 20,
    }]
    key = menu_cache_key(restaurant_id)
    path = f"/restaurants/{restaurant_id}/menu"

    try:
        async with lifespan(app):
            redis = app.state.redis_client
            redis_version = (await redis.info("server"))["redis_version"]
            transport = httpx2.ASGITransport(app=app, raise_app_exceptions=False)
            async with httpx2.AsyncClient(transport=transport, base_url="http://testserver") as client:
                try:
                    warmup = await run_burst(client, path, expected_menu, WARMUP_REQUESTS)
                    trials = []
                    for _ in range(TRIALS):
                        await redis.delete(key, f"{key}:lock")
                        trials.append(await run_burst(client, path, expected_menu, REQUESTS))
                finally:
                    await redis.delete(key, f"{key}:lock")
    finally:
        with connect() as connection:
            connection.execute("DELETE FROM menu_items WHERE id = %s", (item_id,))
            connection.execute("DELETE FROM restaurants WHERE id = %s", (restaurant_id,))

    return {
        "label": label,
        "requests_per_trial": REQUESTS,
        "warmup_requests": WARMUP_REQUESTS,
        "artificial_loader_delay_seconds": LOAD_DELAY,
        "redis_version": redis_version,
        "postgresql_version": postgres_version,
        "cache_ttl_seconds": app.state.cache_ttl,
        "warmup": warmup,
        "trials": trials,
    }


def main():
    parser = argparse.ArgumentParser(description="Measure concurrent cold menu reads")
    parser.add_argument("--label", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a new output path to preserve the recorded run")
    logger.setLevel(logging.WARNING)
    report = asyncio.run(benchmark(args.label), loop_factory=asyncio.SelectorEventLoop)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")
    for trial, result in enumerate(report["trials"], start=1):
        print(
            f"{args.label} trial {trial}: PostgreSQL {result['postgresql_retrievals']}, "
            f"{result['throughput_requests_per_second']:.2f} req/s, median {result['median_ms']:.2f} ms, "
            f"p95 {result['p95_ms']:.2f} ms, errors {result['errors']}"
        )


if __name__ == "__main__":
    main()
