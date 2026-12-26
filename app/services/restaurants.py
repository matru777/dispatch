from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool


RESTAURANT_COLUMNS = "id, name, cuisine, is_open, created_at"


async def list_restaurants(pool: AsyncConnectionPool) -> list[DictRow]:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(
            f"""
            SELECT {RESTAURANT_COLUMNS}
            FROM restaurants
            ORDER BY id
            """
        )
        return await cursor.fetchall()


async def get_restaurant(pool: AsyncConnectionPool, restaurant_id: int) -> DictRow | None:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(
            f"""
            SELECT {RESTAURANT_COLUMNS}
            FROM restaurants
            WHERE id = %s
            """,
            (restaurant_id,),
        )
        return await cursor.fetchone()


async def get_menu(pool: AsyncConnectionPool, restaurant_id: int) -> list[DictRow] | None:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(
            """
            SELECT item.id, item.restaurant_id, item.name, item.price_paise,
                   item.is_available, item.stock
            FROM restaurants AS restaurant
            LEFT JOIN menu_items AS item ON item.restaurant_id = restaurant.id
            WHERE restaurant.id = %s
            ORDER BY item.id
            """,
            (restaurant_id,),
        )
        rows = await cursor.fetchall()

    if not rows:
        return None
    # A left join keeps the restaurant row even when its menu is empty.
    if rows[0]["id"] is None:
        return []
    return rows
