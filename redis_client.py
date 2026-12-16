import os

from redis.asyncio import Redis


def create_redis_client() -> Redis:
    return Redis.from_url(
        os.environ.get("REDIS_URL", "redis://127.0.0.1:56379/0"),
        decode_responses=True,
        socket_connect_timeout=1,
        socket_timeout=1,
    )
