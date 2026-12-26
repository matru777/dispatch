import asyncio
import os

from fastapi import APIRouter, HTTPException, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Gauge, generate_latest
from psycopg import Error
from psycopg_pool import PoolTimeout

from app.core.observability import metrics_authorized


router = APIRouter()


async def collect_database_metrics(pool, registry):
    up = Gauge("dispatch_db_snapshot_up", "Database snapshot collection succeeded", registry=registry)
    try:
        async with asyncio.timeout(0.5), pool.connection(timeout=0.25) as connection:
            cursor = await connection.execute(
                """
                SELECT COUNT(*), COALESCE(EXTRACT(epoch FROM statement_timestamp() - MIN(created_at)), 0)
                FROM outbox_events WHERE published_at IS NULL
                """
            )
            backlog, oldest = await cursor.fetchone()
            cursor = await connection.execute(
                "SELECT state, COUNT(*) FROM delivery_assignment_jobs GROUP BY state"
            )
            jobs = dict(await cursor.fetchall())
    except (Error, PoolTimeout, TimeoutError):
        up.set(0)
        return
    up.set(1)
    Gauge("dispatch_outbox_backlog", "Unpublished outbox rows", registry=registry).set(backlog)
    Gauge("dispatch_outbox_oldest_seconds", "Age of oldest unpublished outbox row", registry=registry).set(max(0, oldest))
    gauge = Gauge("dispatch_assignment_jobs", "Durable assignment jobs", ["state"], registry=registry)
    for state in ("PENDING", "PROCESSING", "COMPLETED", "SKIPPED"):
        gauge.labels(state).set(jobs.get(state, 0))


@router.get("/metrics", include_in_schema=False)
async def metrics(request: Request):
    if not os.getenv("DISPATCH_METRICS_TOKEN"):
        raise HTTPException(404, "Not found")
    if not metrics_authorized(request.headers.get("authorization")):
        raise HTTPException(403, "Metrics access denied")
    registry = CollectorRegistry()
    stats = request.app.state.db_pool.get_stats()
    pool_stats = Gauge("dispatch_postgres_pool_connections", "Pool state by API process", ["state"], registry=registry)
    for name, key in (("size", "pool_size"), ("available", "pool_available"),
                      ("waiting", "requests_waiting"), ("maximum", "pool_max")):
        pool_stats.labels(name).set(stats.get(key, 0))
    if os.getenv("DISPATCH_METRICS_DB_SNAPSHOT") == "true":
        await collect_database_metrics(request.app.state.db_pool, registry)
    return Response(generate_latest() + generate_latest(registry), headers={
        "Content-Type": CONTENT_TYPE_LATEST, "Cache-Control": "no-store",
    })
