import argparse
import asyncio
import json
from datetime import UTC, datetime
from math import ceil, floor
from pathlib import Path
from statistics import median
from time import perf_counter
from uuid import uuid4

import httpx2

from app.core.rate_limit import bucket_key
from app.main import app, lifespan


TRIALS = 3
WAVES = 3
CONCURRENCY = 100
PAUSE_SECONDS = 0.25
ROUTE = "/restaurants"


def http_client(client_ip):
    transport = httpx2.ASGITransport(app=app, client=(client_ip, 50000), raise_app_exceptions=False)
    return httpx2.AsyncClient(transport=transport, base_url="http://testserver")


async def sample(client, wave):
    started = perf_counter()
    try:
        response = await client.get(ROUTE)
    except httpx2.HTTPError as error:
        return {"wave": wave, "error": type(error).__name__, "latency_ms": (perf_counter() - started) * 1000}
    return {
        "wave": wave,
        "status": response.status_code,
        "retry_after": response.headers.get("Retry-After"),
        "latency_ms": (perf_counter() - started) * 1000,
    }


def latency_stats(samples):
    if not samples:
        return None
    latencies = sorted(sample["latency_ms"] for sample in samples)
    return {
        "median_ms": median(latencies),
        "p95_ms": latencies[ceil(0.95 * len(latencies)) - 1],
    }


async def run_trial(redis, settings, client_ip):
    key = bucket_key(client_ip)
    samples = []
    try:
        async with http_client(client_ip) as client:
            seconds, microseconds = await redis.time()
            start_us = seconds * 1_000_000 + microseconds
            started = perf_counter()
            for wave in range(1, WAVES + 1):
                if wave > 1:
                    await asyncio.sleep(PAUSE_SECONDS)
                samples.extend(await asyncio.gather(*(sample(client, wave) for _ in range(CONCURRENCY))))
            elapsed_seconds = perf_counter() - started
            bucket = await redis.hgetall(key)
    finally:
        await redis.delete(key)

    admitted = [sample for sample in samples if sample.get("status") == 200]
    rejected = [
        sample for sample in samples
        if sample.get("status") == 429 and (sample["retry_after"] or "").isdigit()
        and int(sample["retry_after"]) >= 1
    ]
    unexpected = len(samples) - len(admitted) - len(rejected)

    # Bound refill using Redis time.
    final_tokens = float(bucket["tokens"])
    redis_elapsed_us = int(bucket["updated_at_us"]) - start_us
    possible_refill = redis_elapsed_us / 1_000_000 * settings.refill_rate
    max_admissions = settings.capacity + floor(possible_refill)
    credited_refill = len(admitted) + final_tokens - settings.capacity
    tolerance = 1e-9
    budget_respected = (
        0 <= redis_elapsed_us < settings.expiry_ms * 1000
        and len(admitted) <= max_admissions
        and 0 <= final_tokens <= settings.capacity
        and -tolerance <= credited_refill <= possible_refill + tolerance
    )
    return {
        "requests": len(samples),
        "admitted": len(admitted),
        "rejected": len(rejected),
        "unexpected_errors": unexpected,
        "elapsed_seconds": elapsed_seconds,
        "redis_elapsed_us": redis_elapsed_us,
        "possible_refill_tokens": possible_refill,
        "credited_refill_tokens": credited_refill,
        "admitted_above_initial_capacity": max(0, len(admitted) - settings.capacity),
        "final_tokens": final_tokens,
        "max_admissions": max_admissions,
        "budget_respected": budget_respected,
        "latency": latency_stats(samples),
        "admitted_latency": latency_stats(admitted),
        "rejected_latency": latency_stats(rejected),
        "samples": samples,
    }


async def benchmark():
    run_id = uuid4().hex
    client_prefix = f"2001:db8::{run_id[:4]}:{run_id[4:8]}"
    async with lifespan(app):
        settings = app.state.rate_limit
        redis = app.state.redis_client
        if settings is None or redis is None:
            raise RuntimeError("Enable rate limiting with a running Redis service")
        redis_version = (await redis.info("server"))["redis_version"]

        # Warm the restaurant cache with a separate bucket.
        warmup_ip = f"{client_prefix}:0"
        try:
            async with http_client(warmup_ip) as client:
                for _ in range(min(10, settings.capacity)):
                    response = await client.get(ROUTE)
                    response.raise_for_status()
        finally:
            await redis.delete(bucket_key(warmup_ip))

        trials = []
        for trial in range(1, TRIALS + 1):
            trials.append(await run_trial(redis, settings, f"{client_prefix}:{trial}"))

    return {
        "recorded_at": datetime.now(UTC).isoformat(),
        "route": ROUTE,
        "redis_version": redis_version,
        "capacity": settings.capacity,
        "refill_per_second": settings.refill_rate,
        "bucket_expiry_ms": settings.expiry_ms,
        "concurrency": CONCURRENCY,
        "waves": WAVES,
        "pause_seconds": PAUSE_SECONDS,
        "trials": trials,
    }


def main():
    parser = argparse.ArgumentParser(description="Measure concurrent token-bucket admission")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a new output path to preserve the recorded run")
    report = asyncio.run(benchmark(), loop_factory=asyncio.SelectorEventLoop)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")

    for number, trial in enumerate(report["trials"], start=1):
        print(
            f"Trial {number}: {trial['admitted']} admitted, {trial['rejected']} rejected, "
            f"{trial['unexpected_errors']} errors, budget {trial['max_admissions']}, "
            f"median {trial['latency']['median_ms']:.2f} ms, p95 {trial['latency']['p95_ms']:.2f} ms"
        )
    if any(not trial["budget_respected"] or trial["unexpected_errors"] for trial in report["trials"]):
        raise SystemExit("Benchmark observed an unexpected response or invalid token budget")


if __name__ == "__main__":
    main()
