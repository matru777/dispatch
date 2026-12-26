import asyncio
import json
import math
import statistics
import sys
from pathlib import Path
from time import perf_counter_ns
from uuid import uuid4

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from app.core.db import connection_options
from app.core.redis_client import create_redis_client
from app.services.delivery_assignments import closest_partner


GRID_WIDTH = 100
WARMUPS = 20
SAMPLES = 150
LATITUDE = 12.346
LONGITUDE = 77.124
RADIUS_KM = 5


def summarize(samples):
    return {
        "median_ms": round(statistics.median(samples), 4),
        "p95_ms": round(sorted(samples)[math.ceil(0.95 * len(samples)) - 1], 4),
        "samples_ms": samples,
    }


async def benchmark():
    geo_key = f"dispatch:benchmark:delivery:{uuid4().hex}"
    async with (
        await AsyncConnection.connect(**connection_options(), autocommit=True) as connection,
        create_redis_client() as redis,
        connection.cursor(row_factory=dict_row) as cursor,
    ):
        await cursor.execute(
            "CREATE TEMP TABLE delivery_partners (LIKE public.delivery_partners INCLUDING ALL)"
        )
        await cursor.execute(
            """
            INSERT INTO delivery_partners (name, availability, latitude, longitude, location_updated_at)
            SELECT 'Benchmark courier', 'AVAILABLE', 11.35 + lat_index * 0.02,
                   76.13 + lon_index * 0.02, clock_timestamp()
            FROM generate_series(0, %s) AS lat(lat_index)
            CROSS JOIN generate_series(0, %s) AS lon(lon_index)
            RETURNING id, latitude, longitude
            """,
            (GRID_WIDTH - 1, GRID_WIDTH - 1),
        )
        locations = await cursor.fetchall()
        await cursor.execute("ANALYZE delivery_partners")

        async def geo_search():
            return await redis.geosearch(
                geo_key, longitude=LONGITUDE, latitude=LATITUDE, radius=RADIUS_KM, unit="km", sort="ASC",
            )

        async def postgres_search(candidate_ids=None):
            return await closest_partner(cursor, LATITUDE, LONGITUDE, RADIUS_KM, 300, candidate_ids)

        async def verified_geo_search():
            return await postgres_search([int(member) for member in await geo_search()])

        methods = (("redis_geo", geo_search), ("redis_geo_verified", verified_geo_search), ("postgres", postgres_search))
        samples = {name: [] for name, _ in methods}
        try:
            for start in range(0, len(locations), 500):
                values = [
                    value for row in locations[start:start + 500]
                    for value in (row["longitude"], row["latitude"], str(row["id"]))
                ]
                await redis.geoadd(geo_key, values)
            count = len(await geo_search())
            for index in range(WARMUPS + SAMPLES):
                # Rotate the measurement order.
                start_at = index % len(methods)
                results = {}
                for name, method in methods[start_at:] + methods[:start_at]:
                    start = perf_counter_ns()
                    results[name] = await method()
                    if index >= WARMUPS:
                        samples[name].append(round((perf_counter_ns() - start) / 1e6, 6))
                if results["postgres"] is None or results["postgres"] != results["redis_geo_verified"]:
                    raise RuntimeError("Search paths did not find the same closest eligible partner")
        finally:
            await redis.delete(geo_key)

    return {
        "partners": len(locations), "radius_km": RADIUS_KM, "redis_matches": count,
        "warmups_per_path": WARMUPS, "measurements_per_path": SAMPLES,
        "results": {name: summarize(values) for name, values in samples.items()},
    }


if __name__ == "__main__":
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    with asyncio.Runner(loop_factory=loop_factory) as runner:
        result = runner.run(benchmark())
    if len(sys.argv) > 1:
        output = Path(sys.argv[1])
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        name: {key: value for key, value in stats.items() if key != "samples_ms"}
        for name, stats in result["results"].items()
    }, indent=2))
