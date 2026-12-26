from uuid import UUID

from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool


ACCOUNT_COLUMNS = "id, role, customer_id, restaurant_id, delivery_partner_id"


async def register_customer(pool: AsyncConnectionPool, name: str, email: str, password_hash: str) -> DictRow:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("INSERT INTO customers (name, email) VALUES (%s, %s) RETURNING id", (name, email))
        customer = await cursor.fetchone()
        await cursor.execute(
            f"""
            INSERT INTO user_accounts (email, password_hash, role, customer_id)
            VALUES (%s, %s, 'CUSTOMER', %s)
            RETURNING {ACCOUNT_COLUMNS}
            """,
            (email, password_hash, customer["id"]),
        )
        return await cursor.fetchone()


async def find_login(pool: AsyncConnectionPool, email: str) -> DictRow | None:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(
            f"SELECT {ACCOUNT_COLUMNS}, password_hash FROM user_accounts WHERE email = %s", (email,),
        )
        return await cursor.fetchone()


async def find_account(pool: AsyncConnectionPool, account_id: UUID) -> DictRow | None:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(f"SELECT {ACCOUNT_COLUMNS} FROM user_accounts WHERE id = %s", (account_id,))
        return await cursor.fetchone()
