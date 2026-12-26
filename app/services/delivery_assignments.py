import logging
from time import perf_counter
from uuid import UUID

from psycopg import AsyncCursor
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.delivery_geo import nearby_ids
from app.core.observability import ASSIGNMENT_LATENCY, ASSIGNMENT_RESULTS
from app.services.delivery_assignment_jobs import complete_job, lock_current_claim


logger = logging.getLogger(__name__)
SEARCH_RADII_KM = (5, 10, 15)


class AssignmentError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class AssignmentUnavailable(AssignmentError):
    def __init__(self, message: str):
        super().__init__(409, message)


class AssignmentClaimLost(Exception):
    pass


def check_order(order: DictRow | None) -> None:
    if order is None:
        raise AssignmentError(404, "Order not found")
    if order["status"] != "READY":
        raise AssignmentError(409, "Order must be READY for assignment")


async def closest_partner(
    cursor: AsyncCursor[DictRow], latitude: float, longitude: float, radius_km: int,
    freshness_seconds: int, candidate_ids: list[int] | None = None, *, lock: bool = False,
) -> int | None:
    # Haversine distance in kilometers. Clamp rounding near antipodes.
    lock_clause = "FOR UPDATE OF partner SKIP LOCKED" if lock else ""
    await cursor.execute(
        f"""
        SELECT partner.id
        FROM delivery_partners AS partner
        CROSS JOIN LATERAL (
            SELECT 12742 * ASIN(SQRT(LEAST(1.0,
                SIN(RADIANS(partner.latitude - %(latitude)s) / 2)^2
                + COS(RADIANS(%(latitude)s)) * COS(RADIANS(partner.latitude))
                  * SIN(RADIANS(partner.longitude - %(longitude)s) / 2)^2
            ))) AS km
        ) AS distance
        WHERE partner.availability = 'AVAILABLE'
          AND partner.location_updated_at >= clock_timestamp()
              - make_interval(secs => %(freshness)s)
          AND (%(ids)s::bigint[] IS NULL OR partner.id = ANY(%(ids)s::bigint[]))
          AND distance.km <= %(radius)s
        ORDER BY distance.km, partner.id
        LIMIT 1
        {lock_clause}
        """,
        {"latitude": latitude, "longitude": longitude, "freshness": freshness_seconds,
         "radius": radius_km, "ids": candidate_ids},
    )
    partner = await cursor.fetchone()
    return partner["id"] if partner else None


async def assign_candidate(
    pool: AsyncConnectionPool, order_id: int, radius_km: int,
    freshness_seconds: int, candidate_ids: list[int] | None = None, *, claim_token: UUID | None = None,
) -> DictRow | None:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        # Match the order transition lock order.
        await cursor.execute("SELECT status, restaurant_id FROM orders WHERE id = %s FOR UPDATE", (order_id,))
        order = await cursor.fetchone()
        check_order(order)
        if claim_token is not None and not await lock_current_claim(cursor, order_id, claim_token):
            raise AssignmentClaimLost
        await cursor.execute("SELECT 1 FROM delivery_assignments WHERE order_id = %s", (order_id,))
        if await cursor.fetchone() is not None:
            raise AssignmentError(409, "Order already has a delivery assignment")
        await cursor.execute(
            "SELECT latitude, longitude FROM restaurants WHERE id = %s FOR SHARE", (order["restaurant_id"],),
        )
        location = await cursor.fetchone()
        if location["latitude"] is None:
            raise AssignmentUnavailable("Restaurant has no coordinates")

        partner_id = await closest_partner(
            cursor, location["latitude"], location["longitude"], radius_km,
            freshness_seconds, candidate_ids, lock=True,
        )
        if partner_id is None:
            return None
        await cursor.execute(
            "UPDATE delivery_partners SET availability = 'BUSY' WHERE id = %s", (partner_id,),
        )
        await cursor.execute(
            """
            INSERT INTO delivery_assignments (order_id, partner_id)
            VALUES (%s, %s)
            RETURNING order_id, partner_id, assigned_at, completed_at
            """,
            (order_id, partner_id),
        )
        assignment = await cursor.fetchone()
        await complete_job(cursor, order_id)
        return assignment


async def assign_order(
    pool: AsyncConnectionPool, redis: Redis | None, order_id: int, freshness_seconds: int,
    *, claim_token: UUID | None = None,
) -> DictRow:
    started = perf_counter()
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(
            """
            SELECT orders.status, restaurant.latitude, restaurant.longitude
            FROM orders
            JOIN restaurants AS restaurant ON restaurant.id = orders.restaurant_id
            WHERE orders.id = %s
            """,
            (order_id,),
        )
        order = await cursor.fetchone()
    check_order(order)
    if order["latitude"] is None:
        raise AssignmentUnavailable("Restaurant has no coordinates")

    assignment = None
    if redis is not None:
        for radius in SEARCH_RADII_KM:
            try:
                candidates = await nearby_ids(redis, order["latitude"], order["longitude"], radius)
            except RedisError as error:
                logger.warning("Delivery GEO search failed. Using PostgreSQL (%s)", type(error).__name__)
                break
            if candidates:
                assignment = await assign_candidate(
                    pool, order_id, radius, freshness_seconds, candidates, claim_token=claim_token,
                )
                if assignment is not None:
                    break

    if assignment is None:
        assignment = await assign_candidate(
            pool, order_id, SEARCH_RADII_KM[-1], freshness_seconds, claim_token=claim_token,
        )
    if assignment is None:
        raise AssignmentUnavailable("No eligible delivery partner within 15 km")
    source = "manual" if claim_token is None else "automatic"
    ASSIGNMENT_RESULTS.labels(source, "assigned").inc()
    ASSIGNMENT_LATENCY.labels(source).observe(perf_counter() - started)
    return assignment


async def complete_assignment(cursor: AsyncCursor[DictRow], order_id: int) -> None:
    await cursor.execute(
        """
        UPDATE delivery_assignments
        SET completed_at = clock_timestamp()
        WHERE order_id = %s AND completed_at IS NULL
        RETURNING partner_id
        """,
        (order_id,),
    )
    assignment = await cursor.fetchone()
    if assignment is not None:
        await cursor.execute(
            "UPDATE delivery_partners SET availability = 'AVAILABLE' WHERE id = %s",
            (assignment["partner_id"],),
        )
