import asyncio
import os
import socket
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from pydantic import TypeAdapter
from redis.asyncio import Redis

from app.core.cache import get_or_load, logger
from app.core.redis_client import create_redis_client


ADAPTER = TypeAdapter(dict[str, int])
VALUE = {"stock": 20}


class StampedeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        redis_url = os.getenv("DISPATCH_TEST_REDIS_URL", "redis://127.0.0.1:56379/15")
        self.enterContext(patch.dict(os.environ, {"REDIS_URL": redis_url}))
        self.first = await self.enterAsyncContext(create_redis_client())
        self.second = await self.enterAsyncContext(create_redis_client())
        self.key = f"dispatch:test:stampede:{uuid4().hex}"
        self.lock_key = f"{self.key}:lock"
        self.addAsyncCleanup(self.delete_keys, self.key, self.lock_key)

    async def delete_keys(self, *keys):
        await self.first.delete(*keys)

    async def fetch(self, client, load, key=None):
        return await get_or_load(client, key or self.key, ADAPTER, load, ttl=60)

    async def test_independent_clients_coalesce_a_cold_read(self):
        self.assertNotEqual(await self.first.client_id(), await self.second.client_id())
        loading, waiting, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def slow_load():
            loading.set()
            await release.wait()
            return VALUE

        load = AsyncMock(side_effect=slow_load)
        real_set = self.second.set

        async def observe_competitor(key, *args, **kwargs):
            result = await real_set(key, *args, **kwargs)
            if key == self.lock_key and not result:
                waiting.set()
            return result

        with patch.object(self.second, "set", new_callable=AsyncMock, side_effect=observe_competitor):
            async with asyncio.TaskGroup() as tasks:
                owner = tasks.create_task(self.fetch(self.first, load))
                await asyncio.wait_for(loading.wait(), 2)
                follower = tasks.create_task(self.fetch(self.second, load))
                await asyncio.wait_for(waiting.wait(), 2)
                release.set()
        self.assertEqual((owner.result(), follower.result()), (VALUE, VALUE))
        load.assert_awaited_once()
        self.assertIsNone(await self.first.get(self.lock_key))

    async def test_different_keys_load_concurrently(self):
        other_key = f"{self.key}:other"
        self.addAsyncCleanup(self.delete_keys, other_key, f"{other_key}:lock")
        both_loading = asyncio.Barrier(2)

        async def load():
            await asyncio.wait_for(both_loading.wait(), 1)
            return VALUE

        both = await asyncio.gather(self.fetch(self.first, load), self.fetch(self.second, load, other_key))
        self.assertEqual(both, [VALUE, VALUE])
        self.assertEqual(await self.first.exists(self.key, other_key), 2)

    async def test_owner_rechecks_before_loading(self):
        real_set = self.first.set

        async def populate_before_acquisition(key, *args, **kwargs):
            if key == self.lock_key:
                await self.second.set(self.key, ADAPTER.dump_json(VALUE), ex=60)
            return await real_set(key, *args, **kwargs)

        load = AsyncMock()
        with patch.object(self.first, "set", new_callable=AsyncMock, side_effect=populate_before_acquisition):
            self.assertEqual(await self.fetch(self.first, load), VALUE)
        load.assert_not_awaited()
        self.assertIsNone(await self.first.get(self.lock_key))

    async def test_follower_takes_over_an_expired_abandoned_lock(self):
        self.assertTrue(await self.first.set(self.lock_key, "abandoned", nx=True, px=350))
        self.assertGreater(await self.first.pttl(self.lock_key), 0)
        load = AsyncMock(return_value=VALUE)
        self.assertEqual(await self.fetch(self.second, load), VALUE)
        load.assert_awaited_once()
        self.assertEqual(await self.first.get(self.key), ADAPTER.dump_json(VALUE).decode())
        self.assertIsNone(await self.first.get(self.lock_key))

    async def test_expired_owner_cannot_delete_a_replacement_lock(self):
        loading, release = asyncio.Event(), asyncio.Event()

        async def load():
            loading.set()
            await release.wait()
            return VALUE

        async with asyncio.TaskGroup() as tasks:
            owner = tasks.create_task(self.fetch(self.first, load))
            await asyncio.wait_for(loading.wait(), 2)
            self.assertIsNotNone(await self.first.get(self.lock_key))
            await self.second.pexpire(self.lock_key, 1)
            async with asyncio.timeout(2):
                while not await self.second.set(self.lock_key, "replacement", nx=True, px=5_000):
                    await asyncio.sleep(0.01)
            release.set()
        self.assertEqual(owner.result(), VALUE)
        self.assertEqual(await self.second.get(self.lock_key), "replacement")

    async def test_loader_error_releases_lock_and_propagates(self):
        failed = AsyncMock(side_effect=RuntimeError("loader failed"))
        with self.assertRaisesRegex(RuntimeError, "loader failed"):
            await self.fetch(self.first, failed)
        self.assertEqual(await self.second.exists(self.key, self.lock_key), 0)
        self.assertEqual(await self.fetch(self.second, AsyncMock(return_value=VALUE)), VALUE)

    async def test_wait_budget_falls_back_without_populating_or_removing_the_lock(self):
        self.assertTrue(await self.first.set(self.lock_key, "slow-owner", nx=True, px=5_000))
        load = AsyncMock(return_value=VALUE)
        with patch("app.core.cache.LOCK_WAIT_SECONDS", 0.1), self.assertLogs(logger, "WARNING") as observed:
            self.assertEqual(await asyncio.wait_for(self.fetch(self.second, load), 2), VALUE)
        load.assert_awaited_once()
        self.assertIn("Cache lock wait expired", observed.output[0])
        self.assertIsNone(await self.first.get(self.key))
        self.assertEqual(await self.first.get(self.lock_key), "slow-owner")

    async def test_unreachable_redis_falls_back_to_the_loader(self):
        load = AsyncMock(return_value=VALUE)
        with socket.socket() as unused:
            unused.bind(("127.0.0.1", 0))
            port = unused.getsockname()[1]
            async with Redis.from_url(f"redis://127.0.0.1:{port}", socket_connect_timeout=0.2) as unavailable:
                with self.assertLogs(logger, "WARNING") as observed:
                    self.assertEqual(await self.fetch(unavailable, load), VALUE)
        load.assert_awaited_once()
        self.assertIn("Cache read failed", observed.output[0])
