"""Fixtures for a disposable browser demo database."""
import asyncio
import json
import os
from secrets import token_urlsafe
from uuid import uuid4

from psycopg import sql

from app.core.auth import PASSWORD_HASHER
from app.core.db import connect
from app.core.delivery_geo import index_location
from app.core.redis_client import create_redis_client


def create_demo_accounts():
    accounts = {}
    with connect() as connection:
        (restaurant,) = connection.execute(
            """
            INSERT INTO restaurants (name, cuisine, latitude, longitude)
            VALUES ('Tamarind & Co.', 'South Indian', 12.9752, 77.5963) RETURNING id
            """
        ).fetchone()
        connection.execute(
            """
            INSERT INTO menu_items (restaurant_id, name, price_paise, stock)
            VALUES (%s, 'Crispy masala dosa', 18500, 20),
                   (%s, 'Coconut rice bowl', 23500, 20),
                   (%s, 'Filter coffee', 9500, 20)
            """,
            (restaurant, restaurant, restaurant),
        )
        (rider,) = connection.execute(
            """
            INSERT INTO delivery_partners
                (name, availability, latitude, longitude, location_updated_at, location_version)
            VALUES ('Asha Rao', 'AVAILABLE', 12.9756, 77.5967, clock_timestamp(), 1) RETURNING id
            """
        ).fetchone()
        (customer,) = connection.execute("INSERT INTO customers (name, email) VALUES ('Demo Customer', 'customer@example.com') RETURNING id").fetchone()
        (stranger,) = connection.execute("INSERT INTO customers (name, email) VALUES ('Other Customer', 'other@example.com') RETURNING id").fetchone()
        # Keep Pub/Sub channel IDs distinct across Redis logical databases.
        connection.execute(sql.SQL("ALTER TABLE orders ALTER COLUMN id RESTART WITH {}").format(
            sql.Literal(100_000 + uuid4().int % 900_000)
        ))
        for name, role, link in (
            ("customer", "CUSTOMER", customer), ("stranger", "CUSTOMER", stranger),
            ("restaurant", "RESTAURANT", restaurant), ("rider", "DELIVERY_PARTNER", rider),
            ("admin", "ADMIN", None),
        ):
            email, password = f"{name}@example.com", token_urlsafe(18)
            connection.execute(
                """
                INSERT INTO user_accounts (email, password_hash, role, customer_id, restaurant_id, delivery_partner_id)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (email, PASSWORD_HASHER.hash(password), role, link if role == "CUSTOMER" else None,
                 link if role == "RESTAURANT" else None, link if role == "DELIVERY_PARTNER" else None),
            )
            accounts[name] = {"email": email, "password": password}
    return accounts, rider


async def provision_container_demo():
    database = os.environ["POSTGRES_DB"]
    if database != os.getenv("DISPATCH_DEMO_DB"):
        raise SystemExit("Set DISPATCH_DEMO_DB to the name of your disposable database")
    with connect() as connection:
        (in_use,) = connection.execute(
            "SELECT EXISTS (SELECT 1 FROM user_accounts) OR EXISTS (SELECT 1 FROM orders)"
        ).fetchone()
        if in_use:
            raise SystemExit("Demo provisioning requires empty account and order tables")
    accounts, rider = create_demo_accounts()
    async with create_redis_client() as redis:
        if not await index_location(redis, rider, 1, 12.9756, 77.5967):
            raise RuntimeError("Demo rider could not be indexed")
    print(json.dumps(accounts))


if __name__ == "__main__":
    asyncio.run(provision_container_demo())
