from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool

from app.schemas.delivery_partners import ClientAvailability


PARTNER_COLUMNS = "id, name, availability, latitude, longitude, location_updated_at"


class PartnerBusyError(Exception):
    pass


async def register_partner(pool: AsyncConnectionPool, name: str) -> DictRow:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(
            f"""
            INSERT INTO delivery_partners (name)
            VALUES (%s)
            RETURNING {PARTNER_COLUMNS}
            """,
            (name,),
        )
        return await cursor.fetchone()


async def list_partners(pool: AsyncConnectionPool) -> list[DictRow]:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(f"SELECT {PARTNER_COLUMNS} FROM delivery_partners ORDER BY id")
        return await cursor.fetchall()


async def get_partner(pool: AsyncConnectionPool, partner_id: int) -> DictRow | None:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(
            f"SELECT {PARTNER_COLUMNS} FROM delivery_partners WHERE id = %s", (partner_id,),
        )
        return await cursor.fetchone()


async def set_availability(
    pool: AsyncConnectionPool, partner_id: int, availability: ClientAvailability,
) -> DictRow | None:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        # Check BUSY while holding the row lock.
        await cursor.execute(
            """
            SELECT availability
            FROM delivery_partners
            WHERE id = %s
            FOR UPDATE
            """,
            (partner_id,),
        )
        partner = await cursor.fetchone()
        if partner is None:
            return None
        if partner["availability"] == "BUSY":
            raise PartnerBusyError

        await cursor.execute(
            f"""
            UPDATE delivery_partners
            SET availability = %s
            WHERE id = %s
            RETURNING {PARTNER_COLUMNS}
            """,
            (availability, partner_id),
        )
        return await cursor.fetchone()


async def update_location(
    pool: AsyncConnectionPool, partner_id: int, latitude: float, longitude: float,
    *, track: bool = False,
) -> DictRow | None:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(
            f"""
            UPDATE delivery_partners
            SET latitude = %s, longitude = %s, location_updated_at = clock_timestamp(),
                location_version = location_version + 1
            WHERE id = %s
            RETURNING {PARTNER_COLUMNS}, location_version
            """,
            (latitude, longitude, partner_id),
        )
        partner = await cursor.fetchone()
        if track and partner is not None:
            # Resolve the target while the partner row is locked.
            await cursor.execute(
                """
                SELECT order_id
                FROM delivery_assignments
                WHERE partner_id = %s AND completed_at IS NULL
                """,
                (partner_id,),
            )
            assignment = await cursor.fetchone()
            partner["tracking_order_id"] = assignment["order_id"] if assignment else None
        return partner
