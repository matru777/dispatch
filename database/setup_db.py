import logging
from pathlib import Path

from app.core.db import connect


CUSTOMERS = (
    ("Anjali Rao", "anjali@dispatch.example"),
    ("Kabir Shah", "kabir@dispatch.example"),
    ("Meera Nair", "meera@dispatch.example"),
)

RESTAURANTS = (
    ("Monsoon Tiffin Room", "Tamil", (
        ("Idli Sambar", 8000), ("Ghee Pongal", 13000),
        ("Masala Dosa", 15000), ("Medu Vada", 7000),
        ("Lemon Rice", 12000), ("Filter Coffee", 6000),
    )),
    ("Charminar Copper Pot", "Hyderabadi", (
        ("Chicken Dum Biryani", 28000), ("Mutton Biryani", 38000),
        ("Bagara Baingan", 17000), ("Mirchi Ka Salan", 10000),
        ("Double Ka Meetha", 9500), ("Irani Chai", 5000),
    )),
    ("Mustard Boat Kitchen", "Bengali", (
        ("Shorshe Ilish", 38000), ("Kosha Mangsho", 33000),
        ("Luchi and Alur Dom", 14500), ("Cholar Dal", 11500),
        ("Begun Bhaja", 9000), ("Mishti Doi", 8500),
    )),
    ("Golden Tandoor Yard", "Punjabi", (
        ("Dal Makhani", 20000), ("Amritsari Chole Kulche", 18000),
        ("Tandoori Chicken", 31000), ("Kadai Paneer", 23500),
        ("Butter Naan", 5500), ("Sweet Lassi", 9000),
    )),
    ("Sabarmati Farsan House", "Gujarati", (
        ("Khaman Dhokla", 8000), ("Khandvi", 9500),
        ("Undhiyu", 18000), ("Thepla and Chhundo", 9500),
        ("Dal Dhokli", 15000), ("Shrikhand", 9000),
    )),
    ("Konkan Curry Porch", "Goan", (
        ("Goan Fish Curry and Rice", 29500), ("Chicken Xacuti", 24500),
        ("Prawn Balchao", 32500), ("Mushroom Cafreal", 18500),
        ("Goan Poi", 3500), ("Bebinca", 10000),
    )),
    ("Coconut Courtyard Meals", "Kerala", (
        ("Appam and Vegetable Stew", 16000), ("Puttu and Kadala Curry", 14000),
        ("Malabar Parotta", 4500), ("Kerala Chicken Roast", 23500),
        ("Avial", 13500), ("Palada Payasam", 9500),
    )),
    ("Aravalli Rasoi", "Rajasthani", (
        ("Dal Baati Churma", 23000), ("Gatte Ki Sabzi", 15500),
        ("Ker Sangri", 18000), ("Pyaaz Kachori", 5500),
        ("Bajra Roti", 4500), ("Malpua", 8000),
    )),
    ("Deccan Spice Veranda", "Maharashtrian", (
        ("Misal Pav", 13000), ("Sabudana Khichdi", 11000),
        ("Thalipeeth and Curd", 12000), ("Bharli Vangi", 15000),
        ("Kothimbir Vadi", 8500), ("Puran Poli", 7500),
    )),
    ("Mysuru Breakfast House", "Karnataka", (
        ("Thatte Idli", 7000), ("Mysore Masala Dosa", 15500),
        ("Bisi Bele Bath", 13500), ("Chow Chow Bath", 11500),
        ("Ragi Mudde and Bassaru", 16000), ("Mysore Pak", 8500),
    )),
)


def setup_database() -> None:
    schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
    outbox_migration = Path(__file__).with_name("0043_outbox_events.sql").read_text(encoding="utf-8")
    consumer_migration = Path(__file__).with_name("0044_consumer_processing.sql").read_text(encoding="utf-8")
    idempotency_migration = Path(__file__).with_name("0045_api_idempotency.sql").read_text(encoding="utf-8")
    delivery_migration = Path(__file__).with_name("0051_delivery_partners.sql").read_text(encoding="utf-8")
    assignment_migration = Path(__file__).with_name("0052_delivery_assignments.sql").read_text(encoding="utf-8")
    jobs_migration = Path(__file__).with_name("0053_delivery_assignment_jobs.sql").read_text(encoding="utf-8")
    accounts_migration = Path(__file__).with_name("0060_user_accounts.sql").read_text(encoding="utf-8")
    restaurants_inserted = 0
    menu_items_inserted = 0

    with connect() as connection, connection.cursor() as cursor:
        # Serialize schema setup and seeding.
        cursor.execute("SELECT pg_advisory_xact_lock(101)")
        cursor.execute(schema)
        cursor.execute(outbox_migration)
        cursor.execute(consumer_migration)
        cursor.execute(idempotency_migration)
        cursor.execute(delivery_migration)
        cursor.execute(assignment_migration)
        cursor.execute(jobs_migration)
        cursor.execute(accounts_migration)

        # Seed missing customers.
        cursor.executemany(
            """
            INSERT INTO customers (name, email)
            VALUES (%s, %s)
            ON CONFLICT (email) DO NOTHING
            """,
            CUSTOMERS,
        )
        customers_inserted = cursor.rowcount

        # Find or create restaurants.
        for restaurant_name, cuisine, menu in RESTAURANTS:
            cursor.execute(
                """
                SELECT id
                FROM restaurants
                WHERE name = %s
                ORDER BY id
                LIMIT 2
                """,
                (restaurant_name,),
            )
            matches = cursor.fetchall()
            if len(matches) > 1:
                raise ValueError(f"Multiple restaurants named {restaurant_name!r}")

            if matches:
                restaurant_id = matches[0][0]
            else:
                cursor.execute(
                    """
                    INSERT INTO restaurants (name, cuisine)
                    VALUES (%s, %s)
                    RETURNING id
                    """,
                    (restaurant_name, cuisine),
                )
                restaurant_id = cursor.fetchone()[0]
                restaurants_inserted += 1

            # Fill missing menu items.
            for item_name, price_paise in menu:
                cursor.execute(
                    """
                    INSERT INTO menu_items (restaurant_id, name, price_paise)
                    SELECT %s, %s, %s
                    WHERE NOT EXISTS (
                        SELECT 1
                        FROM menu_items
                        WHERE restaurant_id = %s
                          AND name = %s
                    )
                    """,
                    (restaurant_id, item_name, price_paise, restaurant_id, item_name),
                )
                menu_items_inserted += cursor.rowcount

    logging.info(
        "Inserted %d customers, %d restaurants and %d menu items",
        customers_inserted, restaurants_inserted, menu_items_inserted,
    )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    setup_database()
