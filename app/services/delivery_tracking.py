from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool


async def read_tracking(pool: AsyncConnectionPool, order_id: int) -> DictRow | None:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(
            """
            SELECT orders.id AS order_id, orders.status AS order_status, partner.id AS partner_id,
                   partner.latitude, partner.longitude, partner.location_updated_at, partner.location_version
            FROM orders
            LEFT JOIN delivery_assignments AS assignment
                ON assignment.order_id = orders.id AND assignment.completed_at IS NULL
            LEFT JOIN delivery_partners AS partner ON partner.id = assignment.partner_id
            WHERE orders.id = %s
            """,
            (order_id,),
        )
        return await cursor.fetchone()
