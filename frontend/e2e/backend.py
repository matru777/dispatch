"""Disposable backend fixture for the browser tests."""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from aiokafka.admin import AIOKafkaAdminClient, NewTopic
from psycopg import sql

from app.core.db import connect
from app.core.delivery_geo import index_location
from app.core.order_events import kafka_bootstrap_servers
from app.core.redis_client import create_redis_client
from app.workers.delivery_assignment_worker import run_assignment_worker
from app.workers.order_event_worker import run_worker
from app.workers.outbox_relay import run_relay
from database.setup_db import setup_database
from experiments.verify_delivery_assignment_pipeline import fetch
from experiments.verify_delivery_tracking import server
from frontend.e2e.demo_data import create_demo_accounts


DEMO = ROOT / "frontend" / ".demo"
REDIS_URL = "redis://127.0.0.1:56379/10"


async def serve(source, group, accounts):
    stop = asyncio.Event()
    async with server(port=8020):
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(run_relay(stop, source))
            tasks.create_task(run_worker("delivery-assignment", source, group, f"{source}.dlq", stop))
            tasks.create_task(run_assignment_worker(stop))
            ready = DEMO / "accounts.tmp"
            ready.write_text(json.dumps(accounts), encoding="utf-8")
            ready.replace(DEMO / "accounts.json")
            try:
                async with asyncio.timeout(240):
                    while not (DEMO / "stop").exists():
                        await asyncio.sleep(0.25)
                    for _ in range(20):
                        if not await fetch("SELECT 1 FROM outbox_events WHERE published_at IS NULL LIMIT 1"):
                            break
                        await asyncio.sleep(0.2)
            finally:
                stop.set()


async def main():
    suffix = uuid4().hex[:12]
    database, source = f"dispatch_frontend_test_{suffix}", f"dispatch.frontend.test.{suffix}"
    group = f"{source}.assignment"
    admin = AIOKafkaAdminClient(bootstrap_servers=kafka_bootstrap_servers(), request_timeout_ms=5000)
    try:
        await admin.start()
        await admin.create_topics([NewTopic(source, 3, 1), NewTopic(f"{source}.dlq", 1, 1)])
        try:
            with connect() as control:
                control.autocommit = True
                control.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
                try:
                    with patch.dict(os.environ, {
                        "POSTGRES_DB": database, "AUTH_JWT_SECRET": token_urlsafe(32), "DISPATCH_ENV": "local",
                        "REDIS_URL": REDIS_URL, "REDIS_RATE_LIMIT_ENABLED": "false",
                        "DELIVERY_TRACKING_ENABLED": "true", "KAFKA_ORDER_EVENTS_ENABLED": "true",
                        "DELIVERY_LOCATION_FRESHNESS_SECONDS": "300", "DELIVERY_ASSIGNMENT_RETRY_BASE_SECONDS": "1",
                    }):
                        async with create_redis_client() as redis:
                            if await redis.dbsize():
                                raise RuntimeError("Browser verification requires an unused Redis logical database 10")
                            try:
                                setup_database()
                                accounts, rider = create_demo_accounts()
                                assert await index_location(redis, rider, 1, 12.9756, 77.5967)
                                await serve(source, group, accounts)
                                with connect() as connection:
                                    audit = connection.execute(
                                        """
                                        SELECT orders.status, job.state, partner.availability,
                                               partner.location_version, assignment.completed_at IS NOT NULL,
                                               (SELECT COUNT(*) FROM outbox_events AS event
                                                WHERE event.order_id = orders.id AND published_at IS NOT NULL),
                                               (SELECT COUNT(*) FROM processed_events AS processed
                                                JOIN outbox_events AS event ON event.event_id = processed.event_id
                                                WHERE event.order_id = orders.id
                                                  AND processed.consumer_name = 'delivery-assignment'
                                                  AND event.payload->'payload'->>'status' = 'READY')
                                        FROM orders
                                        JOIN delivery_assignment_jobs AS job ON job.order_id = orders.id
                                        JOIN delivery_assignments AS assignment ON assignment.order_id = orders.id
                                        JOIN delivery_partners AS partner ON partner.id = assignment.partner_id
                                        """
                                    ).fetchone()
                                if audit and audit[0] == "DELIVERED":
                                    assert audit[1:3] == ("COMPLETED", "AVAILABLE") and audit[3] >= 3 and audit[4], audit
                                    assert audit[5:] == (6, 1), audit
                                    print("Verified six published events, one consumed READY event, two GPS writes and rider release.", flush=True)
                            finally:
                                keys = [key async for key in redis.scan_iter(match="dispatch:*")]
                                if keys:
                                    await redis.delete(*keys)
                finally:
                    control.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(database)))
        finally:
            await admin.delete_topics([source, f"{source}.dlq"])
            await asyncio.to_thread(
                subprocess.run,
                ["docker", "compose", "--profile", "kafka", "exec", "-T", "kafka",
                 "/opt/kafka/bin/kafka-consumer-groups.sh", "--bootstrap-server", "kafka:29092", "--delete", "--group", group],
                capture_output=True, timeout=20, check=True,
            )
    finally:
        await admin.close()
        (DEMO / "accounts.json").unlink(missing_ok=True)


if __name__ == "__main__":
    os.chdir(ROOT)
    asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop)
