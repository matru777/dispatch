from typing import Literal

from psycopg import AsyncCursor
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool


MAX_BIGINT = 2**63 - 1
MAX_QUANTITY = 2**31 - 1
ORDER_COLUMNS = "id, customer_id, restaurant_id, status, total_price_paise, created_at"
OrderStatus = Literal[
    "PLACED", "ACCEPTED", "PREPARING", "READY", "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"
]
ORDER_TRANSITIONS: dict[OrderStatus, tuple[OrderStatus, ...]] = {
    "PLACED": ("ACCEPTED", "CANCELLED"),
    "ACCEPTED": ("PREPARING", "CANCELLED"),
    "PREPARING": ("READY",),
    "READY": ("OUT_FOR_DELIVERY",),
    "OUT_FOR_DELIVERY": ("DELIVERED",),
    "DELIVERED": (),
    "CANCELLED": (),
}


class OrderError(Exception):
    def __init__(self, kind: Literal["missing", "conflict", "invalid"], message: str):
        super().__init__(message)
        self.kind = kind


async def place_order(
    pool: AsyncConnectionPool,
    customer_id: int,
    restaurant_id: int,
    quantities: dict[int, int],
) -> DictRow:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        return await insert_order(cursor, customer_id, restaurant_id, quantities)


async def insert_order(
    cursor: AsyncCursor[DictRow],
    customer_id: int,
    restaurant_id: int,
    quantities: dict[int, int],
) -> DictRow:
    # The caller owns the transaction, including any checkout writes.
    # Validate the customer and restaurant.
    await cursor.execute("SELECT id FROM customers WHERE id = %s FOR KEY SHARE", (customer_id,))
    if await cursor.fetchone() is None:
        raise OrderError("missing", "Customer not found")

    await cursor.execute(
        "SELECT is_open FROM restaurants WHERE id = %s FOR SHARE", (restaurant_id,)
    )
    restaurant = await cursor.fetchone()
    if restaurant is None:
        raise OrderError("missing", "Restaurant not found")
    if not restaurant["is_open"]:
        raise OrderError("conflict", "Restaurant is closed")

    # Deduct stock in a common lock order for overlapping orders.
    items = []
    total_price = 0
    for menu_item_id, quantity in sorted(quantities.items()):
        unit_price_paise = await deduct_menu_item(cursor, restaurant_id, menu_item_id, quantity)
        total_price += quantity * unit_price_paise
        items.append({
            "menu_item_id": menu_item_id,
            "quantity": quantity,
            "unit_price_paise": unit_price_paise,
        })

    if total_price > MAX_BIGINT:
        raise OrderError("invalid", "Order total exceeds the supported range")

    # Create the order and items.
    await cursor.execute(
        "INSERT INTO orders (customer_id, restaurant_id, total_price_paise) "
        f"VALUES (%s, %s, %s) RETURNING {ORDER_COLUMNS}",
        (customer_id, restaurant_id, total_price),
    )
    order = await cursor.fetchone()
    await cursor.executemany(
        "INSERT INTO order_items (order_id, menu_item_id, quantity, unit_price_paise) "
        "VALUES (%(order_id)s, %(menu_item_id)s, %(quantity)s, %(unit_price_paise)s)",
        [{**item, "order_id": order["id"]} for item in items],
    )
    # Record the initial status.
    await cursor.execute(
        "INSERT INTO order_status_history (order_id, status, changed_at) VALUES (%s, %s, %s)",
        (order["id"], order["status"], order["created_at"]),
    )
    order["items"] = items
    return order


async def deduct_menu_item(
    cursor: AsyncCursor[DictRow], restaurant_id: int, menu_item_id: int, quantity: int
) -> int:
    """Deduct stock and return the current unit price."""
    await cursor.execute(
        """
        UPDATE menu_items
        SET stock = stock - %s
        WHERE id = %s AND restaurant_id = %s AND is_available AND stock >= %s
        RETURNING price_paise
        """,
        (quantity, menu_item_id, restaurant_id, quantity),
    )
    updated = await cursor.fetchone()
    if updated is not None:
        return updated["price_paise"]

    # Identify the failed precondition.
    await cursor.execute(
        "SELECT is_available FROM menu_items WHERE id = %s AND restaurant_id = %s",
        (menu_item_id, restaurant_id),
    )
    entry = await cursor.fetchone()
    if entry is None:
        raise OrderError("invalid", "Every item must be on this restaurant's menu")
    if not entry["is_available"]:
        raise OrderError("conflict", f"Menu item {menu_item_id} is unavailable")
    raise OrderError("conflict", f"Insufficient inventory for menu item {menu_item_id}")


async def get_order(pool: AsyncConnectionPool, order_id: int) -> DictRow | None:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(f"SELECT {ORDER_COLUMNS} FROM orders WHERE id = %s", (order_id,))
        order = await cursor.fetchone()
        if order is None:
            return None
        await cursor.execute(
            "SELECT menu_item_id, quantity, unit_price_paise FROM order_items "
            "WHERE order_id = %s ORDER BY menu_item_id",
            (order_id,),
        )
        order["items"] = await cursor.fetchall()
        return order


async def list_customer_orders(pool: AsyncConnectionPool, customer_id: int) -> list[DictRow]:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("SELECT id FROM customers WHERE id = %s", (customer_id,))
        if await cursor.fetchone() is None:
            raise OrderError("missing", "Customer not found")
        await cursor.execute(
            f"SELECT {ORDER_COLUMNS} FROM orders WHERE customer_id = %s ORDER BY id DESC",
            (customer_id,),
        )
        return await cursor.fetchall()


async def transition_order(
    pool: AsyncConnectionPool, order_id: int, expected: OrderStatus, status: OrderStatus
) -> DictRow:
    allowed = status in ORDER_TRANSITIONS[expected]
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        order = None
        if allowed:
            # Match the expected status.
            await cursor.execute(
                f"UPDATE orders SET status = %s WHERE id = %s AND status = %s RETURNING {ORDER_COLUMNS}",
                (status, order_id, expected),
            )
            order = await cursor.fetchone()

        if order is None:
            await cursor.execute("SELECT status FROM orders WHERE id = %s", (order_id,))
            current = await cursor.fetchone()
            if current is None:
                raise OrderError("missing", "Order not found")
            if not allowed:
                raise OrderError("conflict", f"Cannot transition from {expected} to {status}")
            raise OrderError("conflict", f"Expected status {expected}, found {current['status']}")

        if status == "CANCELLED":
            await restore_inventory(cursor, order_id)

            # Refund any paid order.
            await cursor.execute(
                "INSERT INTO payment_refunds (payment_id, amount_paise) "
                "SELECT id, amount_paise FROM payments WHERE order_id = %s",
                (order_id,),
            )

        # Append the status event.
        await cursor.execute(
            "INSERT INTO order_status_history (order_id, status) VALUES (%s, %s)", (order_id, status)
        )
        return order


async def restore_inventory(cursor: AsyncCursor[DictRow], order_id: int) -> None:
    # Match the placement lock order.
    await cursor.execute(
        "SELECT menu_item_id, quantity FROM order_items WHERE order_id = %s ORDER BY menu_item_id",
        (order_id,),
    )
    items = await cursor.fetchall()
    for item in items:
        await cursor.execute(
            "UPDATE menu_items SET stock = stock + %s WHERE id = %s",
            (item["quantity"], item["menu_item_id"]),
        )


async def get_order_history(pool: AsyncConnectionPool, order_id: int) -> list[DictRow]:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute("SELECT id FROM orders WHERE id = %s", (order_id,))
        if await cursor.fetchone() is None:
            raise OrderError("missing", "Order not found")
        await cursor.execute(
            "SELECT status, changed_at FROM order_status_history WHERE order_id = %s ORDER BY id",
            (order_id,),
        )
        return await cursor.fetchall()
