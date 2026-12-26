import asyncio
import json
import logging
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

from app.core.observability import JsonFormatter, logger
from app.main import app


class ObservationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "DISPATCH_METRICS_TOKEN": "test-only-scrape-token", "DISPATCH_METRICS_DB_SNAPSHOT": "true",
            "REDIS_RATE_LIMIT_ENABLED": "false",
        }))
        self.client = self.enterContext(TestClient(app, backend_options={"loop_factory": asyncio.SelectorEventLoop}))
        self.headers = {"Authorization": "Bearer test-only-scrape-token"}

    def test_metrics_access_and_normalized_route_count(self):
        self.assertEqual(self.client.get("/metrics").status_code, 403)
        with patch.dict(os.environ, {"DISPATCH_METRICS_TOKEN": ""}):
            self.assertEqual(self.client.get("/metrics", headers=self.headers).status_code, 404)
        labels = {"method": "GET", "route": "/restaurants/{restaurant_id}", "status": "404"}
        before = REGISTRY.get_sample_value("dispatch_http_requests_total", labels) or 0
        with self.assertLogs(logger, "INFO") as captured:
            for restaurant_id in (2**63 - 2, 2**63 - 1):
                response = self.client.get(f"/restaurants/{restaurant_id}", headers={
                    "X-Request-ID": "untrusted", "Cookie": "secret-cookie",
                })
                self.assertEqual(response.status_code, 404)
                event = json.loads(JsonFormatter().format(captured.records[-1]))
                self.assertEqual(event["request_id"], response.headers["X-Request-ID"])
                self.assertNotEqual(event["request_id"], "untrusted")
                self.assertEqual(event["route"], labels["route"])
                self.assertNotIn("secret-cookie", json.dumps(event))
                self.assertNotIn(str(restaurant_id), json.dumps(event))
        self.assertEqual(REGISTRY.get_sample_value("dispatch_http_requests_total", labels), before + 2)
        self.assertEqual(REGISTRY.get_sample_value("dispatch_http_requests_in_progress"), 0)
        scrape = self.client.get("/metrics", headers=self.headers)
        self.assertEqual(scrape.status_code, 200)
        self.assertIn("text/plain", scrape.headers["Content-Type"])
        self.assertIn("dispatch_db_snapshot_up 1.0", scrape.text)
        self.assertIn("dispatch_outbox_backlog", scrape.text)
        self.assertIn("dispatch_postgres_pool_connections", scrape.text)
        self.assertNotIn('route="/metrics"', scrape.text)

    def test_initial_lookup_metrics_hit_miss_and_failure(self):
        # Use one dedicated cache namespace to avoid touching existing keys.
        from app.core.cache import get_or_load
        from pydantic import TypeAdapter
        from redis.exceptions import ConnectionError
        from uuid import uuid4

        async def fetch():
            return 7

        async def probe():
            redis = app.state.redis_client
            key = f"test:observability:{uuid4().hex}"
            adapter = TypeAdapter(int)
            try:
                for _ in range(2):
                    self.assertEqual(await get_or_load(redis, key, adapter, fetch, ttl=10), 7)
                with patch.object(redis, "get", side_effect=ConnectionError("test")):
                    self.assertEqual(await get_or_load(redis, key, adapter, fetch, ttl=10), 7)
            finally:
                await redis.delete(key)

        series = [
            ("dispatch_cache_requests_total", {"result": result}) for result in ("miss", "hit", "bypass")
        ] + [("dispatch_cache_failures_total", {"operation": "read"})]
        before = [REGISTRY.get_sample_value(name, labels) or 0 for name, labels in series]
        self.client.portal.call(probe)
        for (name, labels), count in zip(series, before, strict=True):
            self.assertEqual(REGISTRY.get_sample_value(name, labels), count + 1)

    def test_database_snapshot_can_be_disabled_per_instance(self):
        with patch.dict(os.environ, {"DISPATCH_METRICS_DB_SNAPSHOT": "false"}):
            scrape = self.client.get("/metrics", headers=self.headers)
        self.assertIn("dispatch_postgres_pool_connections", scrape.text)
        self.assertNotIn("dispatch_outbox_backlog", scrape.text)
