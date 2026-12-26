from hashlib import sha256

from psycopg import errors

from app.core.db import connect


def expect_violation(connection, label, statement, parameters, expected_error):
    try:
        with connection.transaction():
            connection.execute(statement, parameters)
            raise AssertionError(f"{label}: PostgreSQL accepted the invalid row")
    except expected_error as error:
        print(f"{label}: rejected (SQLSTATE {error.sqlstate})")


def check_database() -> None:
    with connect() as connection:
        version = connection.execute("SHOW server_version").fetchone()[0]
        restaurants = connection.execute(
            """
            SELECT id, name, cuisine, is_open, created_at
            FROM restaurants
            ORDER BY id
            """
        ).fetchall()
        menu_items = connection.execute(
            """
            SELECT id, restaurant_id, name, price_paise, is_available
            FROM menu_items
            ORDER BY id
            """
        ).fetchall()
        if not restaurants or not menu_items:
            raise AssertionError("Run python -m database.setup_db to seed restaurants and menu items first")

        restaurant_id, restaurant_name, cuisine, _, _ = restaurants[0]
        item_id, item_restaurant_id, item_name, price_paise, _ = menu_items[0]
        print(f"PostgreSQL {version}")
        print(f"Rows: {len(restaurants)} restaurants, {len(menu_items)} menu items")
        print(f"Restaurant sample: {restaurant_name} ({cuisine})")
        print(f"Menu sample: {item_name} ({price_paise} paise, restaurant {item_restaurant_id})")
        print(f"Row fingerprint: {sha256(repr((restaurants, menu_items)).encode()).hexdigest()}")

        insert_restaurant = """
            INSERT INTO restaurants (id, name, cuisine)
            OVERRIDING SYSTEM VALUE
            VALUES (%s, %s, %s)
        """
        expect_violation(
            connection, "Restaurant primary key",
            insert_restaurant,
            (restaurant_id, "Constraint check", "Indian"), errors.UniqueViolation,
        )

        insert_menu_item = """
            INSERT INTO menu_items (id, restaurant_id, name, price_paise)
            OVERRIDING SYSTEM VALUE
            VALUES (%s, %s, %s, %s)
        """
        unused_item_id = menu_items[-1][0] + 1
        unused_restaurant_id = restaurants[-1][0] + 1
        expect_violation(
            connection, "Menu item primary key", insert_menu_item,
            (item_id, restaurant_id, "Constraint check", 100), errors.UniqueViolation,
        )
        expect_violation(
            connection, "Menu item foreign key", insert_menu_item,
            (unused_item_id, unused_restaurant_id, "Constraint check", 100),
            errors.ForeignKeyViolation,
        )
        expect_violation(
            connection, "Restaurant name NOT NULL",
            insert_restaurant,
            (unused_restaurant_id, None, "Indian"), errors.NotNullViolation,
        )
        expect_violation(
            connection, "Menu item price NOT NULL", insert_menu_item,
            (unused_item_id, restaurant_id, "Constraint check", None), errors.NotNullViolation,
        )
        expect_violation(
            connection, "Menu item price CHECK", insert_menu_item,
            (unused_item_id, restaurant_id, "Constraint check", -1), errors.CheckViolation,
        )
        with connection.transaction(force_rollback=True):
            connection.execute(insert_menu_item, (unused_item_id, restaurant_id, "Constraint check", 0))
        print("Menu item price CHECK: accepted zero and rolled back the probe")


if __name__ == "__main__":
    check_database()
