"""Check the optional Compose dashboard and scrape actual host processes."""

import asyncio
import os
import subprocess
import sys
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import patch
from uuid import uuid4

import httpx2
from aiokafka.admin import AIOKafkaAdminClient, NewTopic
from psycopg import sql

from app.core.db import connect
from app.core.observability import configure_logging, worker_metrics
from app.core.order_events import kafka_bootstrap_servers
from app.workers.delivery_assignment_worker import run_assignment_worker
from app.workers.order_event_worker import run_worker
from app.workers.outbox_relay import run_relay
from database.setup_db import setup_database
from experiments.verify_delivery_tracking import server


ROLES = ("outbox", "notifications", "analytics", "delivery-assignment", "assignment")


async def run_child(role, topic):
    stop = asyncio.Event()

    async def watch_parent():
        await asyncio.to_thread(sys.stdin.readline)
        stop.set()

    configure_logging()
    with worker_metrics():
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(watch_parent())
            if role == "outbox":
                await run_relay(stop, topic)
            elif role == "assignment":
                await run_assignment_worker(stop)
            else:
                await run_worker(role, topic, f"{topic}.{role}", f"{topic}.dlq", stop)


@asynccontextmanager
async def worker(role, port, topic):
    process = subprocess.Popen(
        [sys.executable, "-m", "experiments.verify_observability", "--worker", role, topic],
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env={**os.environ, "DISPATCH_WORKER_METRICS_PORT": str(port)},
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )
    try:
        yield
    finally:
        try:
            await asyncio.to_thread(process.communicate, b"\n", timeout=10)
        except subprocess.TimeoutExpired:
            process.terminate()
            await asyncio.to_thread(process.wait, 5)


async def verify_targets(topic):
    secret = Path(".observability-grafana-password").read_text().strip()
    async with AsyncExitStack() as resources:
        client = await resources.enter_async_context(httpx2.AsyncClient(trust_env=False, timeout=5))
        for offset, role in enumerate(ROLES, start=9101):
            await resources.enter_async_context(worker(role, offset, topic))
        for port, collect in ((8010, "true"), (8011, "false")):
            base, _ = await resources.enter_async_context(server(port=port, DISPATCH_METRICS_DB_SNAPSHOT=collect))
            assert (await client.get(f"{base}/metrics")).status_code == 403
            assert (await client.get(f"{base}/health")).status_code == 200

        async def query(expression):
            response = await client.get("http://127.0.0.1:59090/api/v1/query", params={"query": expression})
            response.raise_for_status()
            return response.json()["data"]["result"]

        async with asyncio.timeout(35):
            while True:
                targets = await query('up{job=~"dispatch-api|dispatch-worker"}')
                lag = await query("dispatch_kafka_partition_lag")
                if len(targets) == 7 and all(row["value"][1] == "1" for row in targets) and len(lag) == 9:
                    break
                await asyncio.sleep(1)
        assert len(await query("dispatch_db_snapshot_up == 1")) == 1
        assert len(await query('dispatch_http_requests_total{route="/health"}')) == 2
        dashboard = await client.get(
            "http://127.0.0.1:53000/api/dashboards/uid/dispatch-overview", auth=("admin", secret),
        )
        dashboard.raise_for_status()
        panels = dashboard.json()["dashboard"]["panels"]
        grafana = await client.get(
            "http://127.0.0.1:53000/api/datasources/proxy/uid/dispatch-prometheus/api/v1/query",
            params={"query": "dispatch_postgres_pool_connections"},
            auth=("admin", secret),
        )
        grafana.raise_for_status()
        assert grafana.json()["data"]["result"]
        print(f"Prometheus scraped {len(targets)} targets, {len(lag)} Kafka lag series and one database snapshot.")
        print(f"Grafana loaded {len(panels)} panels and its provisioned datasource returned samples.")


async def verify():
    suffix = uuid4().hex[:12]
    database = f"dispatch_observe_{suffix}"
    topic = f"dispatch.observe.verify.{suffix}"
    token = Path(".observability-token").read_text().strip()
    admin = AIOKafkaAdminClient(bootstrap_servers=kafka_bootstrap_servers(), request_timeout_ms=5000)
    try:
        await admin.start()
        await admin.create_topics([NewTopic(topic, 3, 1), NewTopic(f"{topic}.dlq", 1, 1)])
        try:
            with connect() as control:
                control.autocommit = True
                control.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
                try:
                    with patch.dict(os.environ, {
                        "POSTGRES_DB": database, "AUTH_JWT_SECRET": token_urlsafe(32), "DISPATCH_ENV": "local",
                        "DISPATCH_METRICS_TOKEN": token, "DISPATCH_WORKER_METRICS_HOST": "127.0.0.1",
                    }):
                        setup_database()
                        await verify_targets(topic)
                finally:
                    control.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(database)))
        finally:
            await admin.delete_topics([topic, f"{topic}.dlq"])
            groups = [f"{topic}.{role}" for role in ROLES[1:4]]
            cleanup = await asyncio.to_thread(subprocess.run, [
                "docker", "compose", "--profile", "kafka", "exec", "-T", "kafka",
                "/opt/kafka/bin/kafka-consumer-groups.sh", "--bootstrap-server", "kafka:29092",
                "--delete", "--group", *groups,
            ], capture_output=True, text=True, timeout=20)
            if cleanup.returncode:
                print("Could not remove all disposable group names. Groups may not have started.")
    finally:
        await admin.close()


if __name__ == "__main__":
    task = run_child(*sys.argv[2:]) if len(sys.argv) > 1 and sys.argv[1] == "--worker" else verify()
    asyncio.run(task, loop_factory=asyncio.SelectorEventLoop)
