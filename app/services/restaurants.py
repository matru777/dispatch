from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool


RESTAURANT_SELECT = "SELECT id, name, cuisine, is_open, created_at FROM restaurants"


async def list_restaurants(pool: AsyncConnectionPool) -> list[DictRow]:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(RESTAURANT_SELECT + " ORDER BY id")
        return await cursor.fetchall()


async def get_restaurant(pool: AsyncConnectionPool, restaurant_id: int) -> DictRow | None:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(RESTAURANT_SELECT + " WHERE id = %s", (restaurant_id,))
        return await cursor.fetchone()


async def get_menu(pool: AsyncConnectionPool, restaurant_id: int) -> list[DictRow] | None:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(
            """
            SELECT m.id, m.restaurant_id, m.name, m.price_paise, m.is_available, m.stock
            FROM restaurants AS r
            LEFT JOIN menu_items AS m ON m.restaurant_id = r.id
            WHERE r.id = %s
            ORDER BY m.id
            """,
            (restaurant_id,),
        )
        rows = await cursor.fetchall()

    # A restaurant with an empty menu produces one row with NULL menu fields.
    if not rows:
        return None
    if rows[0]["id"] is None:
        return []
    return rows
