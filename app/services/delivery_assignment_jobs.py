from uuid import UUID, uuid4

from psycopg import AsyncConnection, AsyncCursor
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool


async def enqueue_ready_order(connection: AsyncConnection, order_id: int) -> None:
    # Serialize with manual assignment and status changes.
    order = await connection.execute(
        "SELECT id FROM orders WHERE id = %s AND status = 'READY' FOR UPDATE", (order_id,),
    )
    if await order.fetchone() is None:
        return
    await connection.execute(
        """
        INSERT INTO delivery_assignment_jobs (order_id)
        SELECT %s
        WHERE NOT EXISTS (SELECT 1 FROM delivery_assignments WHERE order_id = %s)
        ON CONFLICT (order_id) DO NOTHING
        """,
        (order_id, order_id),
    )


async def claim_job(pool: AsyncConnectionPool, *, lease_seconds: int = 30) -> DictRow | None:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        # Expired processing rows become claimable again.
        await cursor.execute(
            """
            WITH due AS (
                SELECT order_id
                FROM delivery_assignment_jobs
                WHERE state IN ('PENDING', 'PROCESSING')
                  AND next_attempt_at <= statement_timestamp()
                ORDER BY next_attempt_at, order_id
                LIMIT 1
                FOR UPDATE SKIP LOCKED
            )
            UPDATE delivery_assignment_jobs AS job
            SET state = 'PROCESSING', attempts = attempts + 1, claim_token = %s,
                next_attempt_at = clock_timestamp() + make_interval(secs => %s)
            FROM due
            WHERE job.order_id = due.order_id
            RETURNING job.order_id, job.attempts, job.claim_token
            """,
            (uuid4(), lease_seconds),
        )
        return await cursor.fetchone()


async def lock_current_claim(cursor: AsyncCursor[DictRow], order_id: int, token: UUID) -> bool:
    await cursor.execute(
        """
        SELECT 1
        FROM delivery_assignment_jobs
        WHERE order_id = %s AND state = 'PROCESSING' AND claim_token = %s
          AND next_attempt_at > clock_timestamp()
        FOR UPDATE
        """,
        (order_id, token),
    )
    return await cursor.fetchone() is not None


async def complete_job(cursor: AsyncCursor[DictRow], order_id: int) -> None:
    await cursor.execute(
        """
        UPDATE delivery_assignment_jobs
        SET state = 'COMPLETED', finished_at = clock_timestamp(), claim_token = NULL, last_error = NULL
        WHERE order_id = %s AND state IN ('PENDING', 'PROCESSING')
        """,
        (order_id,),
    )


async def settle_unsuccessful_job(
    pool: AsyncConnectionPool, job: DictRow, reason: str, retry_delay: int | None,
) -> bool:
    state = "SKIPPED" if retry_delay is None else "PENDING"
    async with pool.connection() as connection:
        result = await connection.execute(
            """
            UPDATE delivery_assignment_jobs
            SET state = %s, last_error = %s, claim_token = NULL,
                next_attempt_at = clock_timestamp() + make_interval(secs => %s),
                finished_at = CASE WHEN %s = 'SKIPPED' THEN clock_timestamp() END
            WHERE order_id = %s AND state = 'PROCESSING' AND claim_token = %s
              AND next_attempt_at > clock_timestamp()
            """,
            (state, reason, retry_delay or 0, state, job["order_id"], job["claim_token"]),
        )
        return result.rowcount == 1
