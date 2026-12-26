import asyncio
import logging
import sys

from psycopg import AsyncConnection
from redis.asyncio import Redis

from app.core.db import connection_options
from app.core.delivery_geo import index_location
from app.core.redis_client import create_redis_client


async def reconcile_locations(redis: Redis) -> tuple[int, int]:
    async with await AsyncConnection.connect(**connection_options()) as connection:
        rows = await connection.execute(
            """
            SELECT id, location_version, latitude, longitude
            FROM delivery_partners
            WHERE latitude IS NOT NULL
            ORDER BY id
            """
        )
        locations = await rows.fetchall()

    indexed = 0
    for location in locations:
        indexed += await index_location(redis, *location)
    return indexed, len(locations)


async def main() -> int:
    async with create_redis_client() as redis:
        indexed, total = await reconcile_locations(redis)
    print(f"Indexed {indexed}/{total} locations. Lower counts can mean failures or newer locations already indexed.")
    return int(indexed != total)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    with asyncio.Runner(loop_factory=loop_factory) as runner:
        raise SystemExit(runner.run(main()))
