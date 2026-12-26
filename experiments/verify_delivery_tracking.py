"""Verify tracking across local Uvicorn instances and measure request-to-WebSocket latency."""

import asyncio
import json
import math
import os
import socket
import statistics
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryFile
from time import perf_counter_ns
from unittest.mock import patch
from uuid import uuid4

import httpx2
from psycopg import sql
from websockets.asyncio.client import connect as websocket_connect
from websockets.exceptions import ConnectionClosedOK

from app.core.delivery_geo import GEO_KEY, VERSION_KEY
from app.core.db import connect
from app.core.redis_client import create_redis_client
from app.core.tracking_pubsub import tracking_channel
from database.setup_db import setup_database
from experiments.auth_fixture import disposable_account_headers


WARMUPS = 10
SAMPLES = 50


def seed_tracking_order():
    # Pub/Sub channels span Redis logical databases. Use disposable high IDs.
    order_id = 2**61 + (uuid4().int % 2**60)
    partner_id = 2**61 + (uuid4().int % 2**60)
    with connect() as connection:
        (customer_id,) = connection.execute("SELECT MIN(id) FROM customers").fetchone()
        (restaurant_id,) = connection.execute("SELECT MIN(id) FROM restaurants").fetchone()
        connection.execute(
            """
            INSERT INTO orders (id, customer_id, restaurant_id, status, total_price_paise)
            OVERRIDING SYSTEM VALUE VALUES (%s, %s, %s, 'OUT_FOR_DELIVERY', 10000)
            """,
            (order_id, customer_id, restaurant_id),
        )
        connection.execute(
            """
            INSERT INTO delivery_partners
                (id, name, availability, latitude, longitude, location_updated_at, location_version)
            OVERRIDING SYSTEM VALUE VALUES (%s, 'Tracking benchmark', 'BUSY', 12, 77, clock_timestamp(), 1)
            """,
            (partner_id,),
        )
        connection.execute(
            "INSERT INTO delivery_assignments (order_id, partner_id) VALUES (%s, %s)",
            (order_id, partner_id),
        )
    return order_id, partner_id, customer_id


@asynccontextmanager
async def server(port=None, **overrides):
    if port is None:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    args = [
        sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
        "--port", str(port), "--loop", "asyncio:SelectorEventLoop",
        "--ws", "websockets-sansio", "--no-proxy-headers", "--no-access-log",
    ]
    with TemporaryFile() as log:
        process = subprocess.Popen(
            args, env={**os.environ, **overrides}, stdout=log, stderr=log,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        try:
            async with httpx2.AsyncClient(trust_env=False, timeout=1) as client, asyncio.timeout(10):
                while True:
                    if process.poll() is not None:
                        log.seek(0)
                        raise RuntimeError(log.read().decode(errors="replace"))
                    try:
                        if (await client.get(f"{base}/health")).status_code == 200:
                            break
                    except httpx2.TransportError:
                        pass
                    await asyncio.sleep(0.05)
            yield base, process.pid
        finally:
            if process.poll() is None:
                process.terminate()
            await asyncio.to_thread(process.wait, 5)


@asynccontextmanager
async def tracking_socket(client, base, path, credentials):
    session = await client.post(f"{base}{path}/session", headers=credentials)
    session.raise_for_status()
    headers = {"Cookie": f"dispatch_tracking={session.cookies['dispatch_tracking']}"}
    async with websocket_connect(
        base.replace("http://", "ws://") + path, proxy=None, compression=None, additional_headers=headers,
    ) as connection:
        yield connection


async def receive(websocket, timeout=3):
    return json.loads(await asyncio.wait_for(websocket.recv(), timeout))


async def patch_location(client, base, partner_id, latitude):
    response = await client.patch(f"{base}/delivery-partners/{partner_id}/location", json={
        "latitude": latitude, "longitude": 77,
    })
    response.raise_for_status()


async def verify_servers(order_id, partner_id, customer_id):
    path = f"/orders/{order_id}/tracking"
    channel = tracking_channel(order_id)
    samples = []
    owner = disposable_account_headers("CUSTOMER", customer_id)
    rider = disposable_account_headers("DELIVERY_PARTNER", partner_id)
    async with (
        server() as (writer, writer_pid), server() as (subscriber, subscriber_pid),
        httpx2.AsyncClient(trust_env=False, headers=rider) as client, create_redis_client() as redis,
        tracking_socket(client, writer, path, owner) as local,
        tracking_socket(client, subscriber, path, owner) as remote,
    ):
        assert writer_pid != subscriber_pid
        initial = await receive(local)
        assert initial == await receive(remote)
        assert initial["type"] == "snapshot"
        assert (await redis.pubsub_numsub(channel))[0][1] == 2

        async def timed_receive(websocket, start):
            update = await receive(websocket)
            return update, (perf_counter_ns() - start) / 1e6

        for index in range(WARMUPS + SAMPLES):
            started = perf_counter_ns()
            if index == WARMUPS:
                timed_start = started
            _, (local_update, _), (remote_update, elapsed) = await asyncio.gather(
                patch_location(client, writer, partner_id, 12 + (index + 1) * 0.0001),
                timed_receive(local, started),
                timed_receive(remote, started),
            )
            assert local_update == remote_update and remote_update["type"] == "update"
            assert remote_update["tracking"]["location_version"] == index + 2
            if index >= WARMUPS:
                samples.append(round(elapsed, 6))
        timed_duration = (perf_counter_ns() - timed_start) / 1e9

        async with server(
            REDIS_URL="redis://127.0.0.1:1/0", DELIVERY_TRACKING_REFRESH_SECONDS="1",
        ) as (degraded, _), tracking_socket(client, degraded, path, owner) as polling:
            assert (await receive(polling))["tracking"]["location_version"] == WARMUPS + SAMPLES + 1
            await patch_location(client, degraded, partner_id, 13)
            recovered = (await receive(polling, timeout=5))["tracking"]
            assert recovered["location_version"] == WARMUPS + SAMPLES + 2
            assert recovered["latitude"] == 13

        response = await client.patch(f"{writer}/orders/{order_id}/status", json={
            "expected_status": "OUT_FOR_DELIVERY", "status": "DELIVERED",
        })
        response.raise_for_status()
        for subscriber_socket in (local, remote):
            assert await receive(subscriber_socket) == {
                "type": "ended", "order_id": order_id, "order_status": "DELIVERED",
            }
            try:
                await asyncio.wait_for(subscriber_socket.recv(), 3)
            except ConnectionClosedOK:
                pass
            else:
                raise RuntimeError("Tracking socket remained open after delivery")
        async with asyncio.timeout(3):
            while (await redis.pubsub_numsub(channel))[0][1]:
                await asyncio.sleep(0.05)
    return {
        "warmups": WARMUPS, "measurements": SAMPLES, "writer_pid": writer_pid, "remote_subscriber_pid": subscriber_pid,
        "median_ms": statistics.median(samples), "p95_ms": sorted(samples)[math.ceil(0.95 * len(samples)) - 1],
        "p99_ms": sorted(samples)[math.ceil(0.99 * len(samples)) - 1],
        "seconds": timed_duration, "updates_per_second": len(samples) / timed_duration,
        "unexpected_error_rate": 0.0,
        "samples_ms": samples, "redis_outage_polling_verified": True, "remaining_subscribers": 0,
    }


async def verify():
    database = f"tracking_verify_{uuid4().hex[:16]}"
    with connect() as control:
        control.autocommit = True
        control.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
        try:
            with patch.dict(os.environ, {
                "POSTGRES_DB": database, "DELIVERY_TRACKING_ENABLED": "true", "DELIVERY_TRACKING_REFRESH_SECONDS": "30",
                "KAFKA_ORDER_EVENTS_ENABLED": "false", "REDIS_RATE_LIMIT_ENABLED": "false",
                "AUTH_JWT_SECRET": token_urlsafe(32), "DISPATCH_ENV": "local",
            }):
                setup_database()
                order_id, partner_id, customer_id = seed_tracking_order()
                try:
                    return await verify_servers(order_id, partner_id, customer_id)
                finally:
                    async with create_redis_client() as redis:
                        await redis.zrem(GEO_KEY, str(partner_id))
                        await redis.hdel(VERSION_KEY, str(partner_id))
        finally:
            control.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(database)))


if __name__ == "__main__":
    result = asyncio.run(verify(), loop_factory=asyncio.SelectorEventLoop)
    if len(sys.argv) > 1:
        output = Path(sys.argv[1])
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in result.items() if key != "samples_ms"}, indent=2))
