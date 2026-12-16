import asyncio
import json
from uuid import uuid4

from app.main import app, lifespan
from app.core.redis_client import create_redis_client


async def check_redis():
    prefix = f"dispatch:check:{uuid4().hex}"
    value_key = f"{prefix}:json"
    counter_key = f"{prefix}:counter"
    payload = {"restaurant_id": 1, "items": ["Idli Sambar"], "is_open": True}

    async with lifespan(app):
        client = app.state.redis_client
        assert client is not None, "Redis client could not be configured"
        client_id = await client.client_id()
        try:
            pong = await client.ping()
            written = await client.set(value_key, json.dumps(payload))
            raw = await client.get(value_key)
            exists = await client.exists(value_key)
            assert pong is True and written is True and exists == 1
            assert raw == json.dumps(payload) and json.loads(raw) == payload
            print(f"PING {pong}, SET {written}, GET {raw}, EXISTS {exists}")
            print("JSON round trip matched")

            persistent_ttl = await client.ttl(value_key)
            expires = await client.expire(value_key, 2)
            expiring_ttl = await client.ttl(value_key)
            assert persistent_ttl == -1 and expires is True and 0 <= expiring_ttl <= 2
            print(f"TTL before EXPIRE {persistent_ttl}, EXPIRE {expires}, TTL after EXPIRE {expiring_ttl}")

            first, second = await client.incr(counter_key), await client.incr(counter_key)
            deleted = await client.delete(counter_key)
            counter_exists = await client.exists(counter_key)
            assert (first, second, deleted, counter_exists) == (1, 2, 1, 0)
            print(f"INCR {first}, INCR {second}, DEL {deleted}, EXISTS after DEL {counter_exists}")

            await asyncio.sleep(2.1)
            expired = await client.get(value_key)
            expired_exists = await client.exists(value_key)
            expired_ttl = await client.ttl(value_key)
            assert (expired, expired_exists, expired_ttl) == (None, 0, -2)
            print(f"After automatic expiration, GET {expired}, EXISTS {expired_exists}, TTL {expired_ttl}")
            final_id = await client.client_id()
            assert final_id == client_id
            print(f"Redis CLIENT ID before and after commands matched ({client_id})")
        finally:
            await client.delete(value_key, counter_key)

    async with create_redis_client() as observer:
        for _ in range(20):
            if all(int(row["id"]) != client_id for row in await observer.client_list()):
                print(f"Redis connection {client_id} was closed at application shutdown")
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError("Application Redis connection survived shutdown")


if __name__ == "__main__":
    asyncio.run(check_redis(), loop_factory=asyncio.SelectorEventLoop)
