import asyncio
import os
import unittest
from time import monotonic
from unittest.mock import patch
from uuid import uuid4

import httpx2
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError

from app.core.rate_limit import (
    RateLimitSettings,
    bucket_key,
    consume_token,
    logger,
    rate_limit_settings,
)
from app.core.redis_client import create_redis_client
from app.main import app
from app.services import restaurants


class RateLimitSettingsTests(unittest.TestCase):
    def test_disabled_by_default(self):
        with patch.dict(os.environ, clear=True):
            self.assertIsNone(rate_limit_settings())

    def test_enabled_defaults_and_fractional_rate(self):
        with patch.dict(os.environ, {"REDIS_RATE_LIMIT_ENABLED": "true"}, clear=True):
            self.assertEqual(rate_limit_settings(), RateLimitSettings(60, 10, 6000))
            os.environ["REDIS_RATE_LIMIT_REFILL_PER_SECOND"] = "0.25"
            self.assertEqual(rate_limit_settings(), RateLimitSettings(60, 0.25, 240000))

    def test_invalid_settings_fail_at_startup(self):
        for settings in (
            {"REDIS_RATE_LIMIT_ENABLED": "maybe"},
            {"REDIS_RATE_LIMIT_CAPACITY": "0"},
            {"REDIS_RATE_LIMIT_REFILL_PER_SECOND": "0"},
            {"REDIS_RATE_LIMIT_REFILL_PER_SECOND": "nan"},
            {"REDIS_RATE_LIMIT_REFILL_PER_SECOND": "1e-300"},
        ):
            with self.subTest(settings=settings):
                environment = {"REDIS_RATE_LIMIT_ENABLED": "true", **settings}
                with patch.dict(os.environ, environment, clear=True), self.assertRaises(ValueError):
                    rate_limit_settings()


class RateLimitIntegrationTests(unittest.TestCase):
    def setUp(self):
        address = uuid4().hex
        self.client_ip = f"2001:db8::{address[:4]}:{address[4:8]}:1"
        self.other_ip = f"2001:db8::{address[:4]}:{address[4:8]}:2"
        self.key = bucket_key(self.client_ip)
        self.redis_url = os.getenv("DISPATCH_TEST_RATE_LIMIT_REDIS_URL", "redis://127.0.0.1:56379/11")
        self.enterContext(patch.dict(os.environ, {
            "REDIS_URL": self.redis_url,
            "REDIS_RATE_LIMIT_ENABLED": "true",
            "REDIS_RATE_LIMIT_CAPACITY": "4",
            "REDIS_RATE_LIMIT_REFILL_PER_SECOND": "0.001",
        }))
        self.client = self.enterContext(TestClient(
            app, client=(self.client_ip, 50000),
            backend_options={"loop_factory": asyncio.SelectorEventLoop},
        ))
        self.redis = app.state.redis_client
        self.call = self.client.portal.call
        self.call(self.redis.ping)
        self.addCleanup(self.call, self.redis.delete, self.key, bucket_key(self.other_ip))

    def test_admission_and_rejection_share_one_budget_across_routes(self):
        for _ in range(4):
            self.assertEqual(self.client.get("/restaurants").status_code, 200)
        rejected = self.client.post("/orders", json={})
        self.assertEqual(rejected.status_code, 429)
        self.assertEqual(rejected.json(), {"detail": "Too many requests"})
        self.assertGreaterEqual(int(rejected.headers["Retry-After"]), 1)

    def test_fractional_refill_over_time(self):
        async def verify():
            settings = RateLimitSettings(2, 0.5, 4000)
            for _ in range(2):
                self.assertEqual(await consume_token(self.redis, self.client_ip, settings), (True, 0))

            await asyncio.sleep(0.2)
            allowed, retry_ms = await consume_token(self.redis, self.client_ip, settings)
            self.assertFalse(allowed)
            self.assertGreater(retry_ms, 0)
            self.assertLess(retry_ms, 2000)
            self.assertTrue(0 < float(await self.redis.hget(self.key, "tokens")) < 1)

            await asyncio.sleep(retry_ms / 1000)
            self.assertEqual(await consume_token(self.redis, self.client_ip, settings), (True, 0))

        self.call(verify)

    def test_refill_caps_balance_at_capacity(self):
        async def verify():
            seconds, microseconds = await self.redis.time()
            older_timestamp = seconds * 1_000_000 + microseconds - 60_000_000
            await self.redis.hset(self.key, mapping={"tokens": "0", "updated_at_us": str(older_timestamp)})
            settings = RateLimitSettings(4, 1, 4000)
            self.assertEqual(await consume_token(self.redis, self.client_ip, settings), (True, 0))
            self.assertEqual(float(await self.redis.hget(self.key, "tokens")), 3)

        self.call(verify)

    def test_connection_ips_have_independent_buckets_and_ignore_forwarded_header(self):
        for _ in range(4):
            self.assertEqual(self.client.get("/restaurants").status_code, 200)
        forged = self.client.get("/restaurants", headers={"X-Forwarded-For": self.other_ip})
        self.assertEqual(forged.status_code, 429)
        self.assertFalse(self.call(self.redis.exists, bucket_key(self.other_ip)))

        async def other_request():
            transport = httpx2.ASGITransport(app=app, client=(self.other_ip, 50001))
            async with httpx2.AsyncClient(transport=transport, base_url="http://testserver") as client:
                return await client.get("/restaurants", headers={"X-Forwarded-For": self.client_ip})

        self.assertEqual(self.call(other_request).status_code, 200)

    def test_concurrent_requests_respect_token_budget(self):
        async def burst():
            transport = httpx2.ASGITransport(app=app, client=(self.client_ip, 50000))
            async with httpx2.AsyncClient(transport=transport, base_url="http://testserver") as client:
                return await asyncio.gather(*(client.get("/restaurants") for _ in range(100)))

        responses = self.call(burst)
        self.assertCountEqual([response.status_code for response in responses], [200] * 4 + [429] * 96)

    def test_independent_redis_clients_share_state(self):
        async def verify():
            settings = RateLimitSettings(2, 0.001, 2_000_000)
            async with create_redis_client() as other:
                self.assertNotEqual(await self.redis.client_id(), await other.client_id())
                self.assertEqual(await consume_token(self.redis, self.client_ip, settings), (True, 0))
                self.assertEqual(await consume_token(other, self.client_ip, settings), (True, 0))
                allowed, retry_ms = await consume_token(self.redis, self.client_ip, settings)
                self.assertFalse(allowed)
                self.assertGreater(retry_ms, 0)

        self.call(verify)

    def test_exempt_endpoints_skip_redis_even_after_exhaustion(self):
        for _ in range(4):
            self.assertEqual(self.client.get("/restaurants").status_code, 200)
        self.assertEqual(self.client.get("/restaurants").status_code, 429)
        with patch.object(self.redis, "eval", side_effect=AssertionError("Exempt route used Redis")):
            for path in ("/health", "/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"):
                with self.subTest(path=path):
                    self.assertEqual(self.client.get(path).status_code, 200)

    def test_redis_error_fails_open_and_logs(self):
        with (
            patch.object(self.redis, "eval", side_effect=RedisConnectionError("test outage")),
            self.assertLogs(logger, "WARNING") as logs,
        ):
            self.assertEqual(self.client.get("/restaurants").status_code, 200)
        self.assertIn("Admitting request", logs.output[0])
        self.assertFalse(self.call(self.redis.exists, self.key))

    def test_cached_responses_still_consume_tokens(self):
        self.assertEqual(self.client.get("/restaurants").status_code, 200)
        with patch.object(
            restaurants, "list_restaurants", side_effect=AssertionError("Warm cache queried PostgreSQL")
        ):
            for _ in range(3):
                self.assertEqual(self.client.get("/restaurants").status_code, 200)
            self.assertEqual(self.client.get("/restaurants").status_code, 429)

    def test_inactive_bucket_expires(self):
        async def verify():
            settings = RateLimitSettings(1, 2, 500)
            self.assertEqual(await consume_token(self.redis, self.client_ip, settings), (True, 0))
            self.assertTrue(0 < await self.redis.pttl(self.key) <= 500)
            deadline = monotonic() + 5
            while await self.redis.exists(self.key) and monotonic() < deadline:
                await asyncio.sleep(0.05)
            self.assertEqual(await self.redis.pttl(self.key), -2)
            self.assertEqual(await consume_token(self.redis, self.client_ip, settings), (True, 0))

        self.call(verify)
