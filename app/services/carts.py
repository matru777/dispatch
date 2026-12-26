from psycopg import AsyncCursor
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool

from app.core.idempotency import SavedResponse, discard_reservation, reserve_or_replay, save_response
from app.core.outbox import enqueue_order_placed
from app.schemas.carts import CheckoutResponse, PaymentOutcome
from app.schemas.orders import MAX_BIGINT, MAX_QUANTITY
from app.services.orders import OrderError, insert_order


# Lock the customer cart.
async def lock_cart(cursor: AsyncCursor[DictRow], customer_id: int) -> DictRow:
    # Keep the row after checkout so later writes use the same lock.
    await cursor.execute(
        """
        INSERT INTO carts (customer_id)
        SELECT customer.id
        FROM customers AS customer
        WHERE customer.id = %s
          AND NOT EXISTS (
              SELECT 1
              FROM carts
              WHERE customer_id = customer.id
          )
        ON CONFLICT (customer_id) DO NOTHING
        """,
        (customer_id,),
    )
    await cursor.execute(
        """
        SELECT restaurant_id
        FROM carts
        WHERE customer_id = %s
        FOR UPDATE
        """,
        (customer_id,),
    )
    cart = await cursor.fetchone()
    if cart is None:
        raise OrderError("missing", "Customer not found")
    return cart


# Read current menu prices.
async def read_cart(cursor: AsyncCursor[DictRow], customer_id: int) -> DictRow:
    await cursor.execute(
        """
        SELECT cart.restaurant_id,
               item.menu_item_id,
               menu.name,
               item.quantity,
               menu.price_paise AS unit_price_paise
        FROM customers AS customer
        LEFT JOIN carts AS cart ON cart.customer_id = customer.id
        LEFT JOIN cart_items AS item ON item.customer_id = cart.customer_id
        LEFT JOIN menu_items AS menu ON menu.id = item.menu_item_id
        WHERE customer.id = %s
        ORDER BY item.menu_item_id
        """,
        (customer_id,),
    )
    rows = await cursor.fetchall()
    if not rows:
        raise OrderError("missing", "Customer not found")
    items = [row for row in rows if row["menu_item_id"] is not None]
    total_price_paise = sum(item["quantity"] * item["unit_price_paise"] for item in items)
    return {
        "customer_id": customer_id,
        "restaurant_id": rows[0]["restaurant_id"],
        "items": items,
        "total_price_paise": total_price_paise,
    }


async def get_cart(pool: AsyncConnectionPool, customer_id: int) -> DictRow:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        return await read_cart(cursor, customer_id)


async def add_item(
    pool: AsyncConnectionPool, customer_id: int, menu_item_id: int, quantity: int
) -> DictRow:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        cart = await lock_cart(cursor, customer_id)

        # Enforce one restaurant.
        await cursor.execute("SELECT restaurant_id FROM menu_items WHERE id = %s", (menu_item_id,))
        menu_item = await cursor.fetchone()
        if menu_item is None:
            raise OrderError("missing", "Menu item not found")
        restaurant_id = menu_item["restaurant_id"]
        if cart["restaurant_id"] is None:
            await cursor.execute(
                "UPDATE carts SET restaurant_id = %s WHERE customer_id = %s",
                (restaurant_id, customer_id),
            )
        elif cart["restaurant_id"] != restaurant_id:
            raise OrderError("conflict", "Cart items must be from one restaurant")

        # Guard against quantity overflow.
        await cursor.execute(
            """
            INSERT INTO cart_items (customer_id, menu_item_id, quantity)
            VALUES (%s, %s, %s)
            ON CONFLICT (customer_id, menu_item_id)
            DO UPDATE
                SET quantity = cart_items.quantity + EXCLUDED.quantity
                WHERE cart_items.quantity <= %s - EXCLUDED.quantity
            """,
            (customer_id, menu_item_id, quantity, MAX_QUANTITY),
        )
        if cursor.rowcount == 0:
            raise OrderError("invalid", "Cart item quantity exceeds the supported range")
        return await read_cart(cursor, customer_id)


async def update_quantity(
    pool: AsyncConnectionPool, customer_id: int, menu_item_id: int, quantity: int
) -> DictRow:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        await lock_cart(cursor, customer_id)
        await cursor.execute(
            """
            UPDATE cart_items
            SET quantity = %s
            WHERE customer_id = %s
              AND menu_item_id = %s
            """,
            (quantity, customer_id, menu_item_id),
        )
        if cursor.rowcount == 0:
            raise OrderError("missing", "Cart item not found")
        return await read_cart(cursor, customer_id)


async def remove_item(pool: AsyncConnectionPool, customer_id: int, menu_item_id: int) -> DictRow:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        await lock_cart(cursor, customer_id)
        await cursor.execute(
            "DELETE FROM cart_items WHERE customer_id = %s AND menu_item_id = %s",
            (customer_id, menu_item_id),
        )
        if cursor.rowcount == 0:
            raise OrderError("missing", "Cart item not found")

        # Reset the empty cart.
        await cursor.execute(
            """
            UPDATE carts
            SET restaurant_id = NULL
            WHERE customer_id = %s
              AND NOT EXISTS (
                  SELECT 1
                  FROM cart_items
                  WHERE customer_id = %s
              )
            """,
            (customer_id, customer_id),
        )
        return await read_cart(cursor, customer_id)


# Purchase the locked cart.
async def checkout(
    pool: AsyncConnectionPool, customer_id: int, payment_outcome: PaymentOutcome,
    *, events_enabled: bool = False, idempotency_key: str | None = None,
) -> DictRow | SavedResponse:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        if idempotency_key is not None:
            scope = (customer_id, "checkout", idempotency_key)
            replay = await reserve_or_replay(cursor, scope, {"payment_outcome": payment_outcome})
            if replay is not None:
                return replay

        # Lock before reading contents.
        await lock_cart(cursor, customer_id)
        cart = await read_cart(cursor, customer_id)
        items = cart["items"]
        if not items:
            raise OrderError("conflict", "Cart is empty")

        if payment_outcome == "SUCCESS":
            # Create within this transaction.
            quantities = {item["menu_item_id"]: item["quantity"] for item in items}
            order = await insert_order(cursor, customer_id, cart["restaurant_id"], quantities)
            amount_paise = order["total_price_paise"]
            payment_status = "SUCCEEDED"
        else:
            order = None
            amount_paise = cart["total_price_paise"]
            payment_status = "DECLINED"
            if amount_paise > MAX_BIGINT:
                raise OrderError("invalid", "Cart total exceeds the supported range")

        # Record the payment outcome.
        order_id = order["id"] if order is not None else None
        await cursor.execute(
            """
            INSERT INTO payments (customer_id, order_id, amount_paise, status)
            VALUES (%s, %s, %s, %s)
            RETURNING id, customer_id, order_id, amount_paise, status, created_at
            """,
            (customer_id, order_id, amount_paise, payment_status),
        )
        payment = await cursor.fetchone()

        if order is not None:
            # Clear the purchased cart.
            await cursor.execute("DELETE FROM cart_items WHERE customer_id = %s", (customer_id,))
            await cursor.execute(
                "UPDATE carts SET restaurant_id = NULL WHERE customer_id = %s",
                (customer_id,),
            )
            if events_enabled:
                await enqueue_order_placed(cursor, order, source="checkout")
        result = {"order": order, "payment": payment}
        if idempotency_key is not None:
            if order is None:
                # Keep the declined payment audit without reserving the key.
                await discard_reservation(cursor, scope)
            else:
                await save_response(cursor, scope, CheckoutResponse.model_validate(result))
        return result
