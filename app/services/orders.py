from typing import Literal

from psycopg import AsyncCursor
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool

from app.core.idempotency import SavedResponse, reserve_or_replay, save_response
from app.core.outbox import enqueue_order_placed, enqueue_status_changed
from app.schemas.orders import MAX_BIGINT, OrderResponse, OrderStatus
from app.services.delivery_assignments import complete_assignment

ORDER_COLUMNS = "id, customer_id, restaurant_id, status, total_price_paise, created_at"


async def get_order_parties(pool: AsyncConnectionPool, order_id: int) -> DictRow | None:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(
            """
            SELECT orders.customer_id, orders.restaurant_id, assignment.partner_id
            FROM orders
            LEFT JOIN delivery_assignments AS assignment
                ON assignment.order_id = orders.id AND assignment.completed_at IS NULL
            WHERE orders.id = %s
            """,
            (order_id,),
        )
        return await cursor.fetchone()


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
    *,
    events_enabled: bool = False,
    idempotency_key: str | None = None,
) -> DictRow | SavedResponse:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        if idempotency_key is not None:
            scope = (customer_id, "place_order", idempotency_key)
            replay = await reserve_or_replay(
                cursor, scope, {"restaurant_id": restaurant_id, "quantities": sorted(quantities.items())}
            )
            if replay is not None:
                return replay
        order = await insert_order(cursor, customer_id, restaurant_id, quantities)
        if events_enabled:
            await enqueue_order_placed(cursor, order, source="direct")
        if idempotency_key is not None:
            await save_response(cursor, scope, OrderResponse.model_validate(order))
        return order


# Write order within caller's transaction.
async def insert_order(
    cursor: AsyncCursor[DictRow],
    customer_id: int,
    restaurant_id: int,
    quantities: dict[int, int],
) -> DictRow:
    # Validate the customer.
    await cursor.execute(
        """
        SELECT id
        FROM customers
        WHERE id = %s
        FOR KEY SHARE
        """,
        (customer_id,),
    )
    if await cursor.fetchone() is None:
        raise OrderError("missing", "Customer not found")

    # Validate the restaurant.
    await cursor.execute(
        """
        SELECT is_open
        FROM restaurants
        WHERE id = %s
        FOR SHARE
        """,
        (restaurant_id,),
    )
    restaurant = await cursor.fetchone()
    if restaurant is None:
        raise OrderError("missing", "Restaurant not found")
    if not restaurant["is_open"]:
        raise OrderError("conflict", "Restaurant is closed")

    # Take stock write locks in ID order to prevent circular waits.
    items = []
    total_price_paise = 0
    for menu_item_id, quantity in sorted(quantities.items()):
        unit_price_paise = await deduct_menu_item(cursor, restaurant_id, menu_item_id, quantity)
        total_price_paise += quantity * unit_price_paise
        items.append({
            "menu_item_id": menu_item_id,
            "quantity": quantity,
            "unit_price_paise": unit_price_paise,
        })

    if total_price_paise > MAX_BIGINT:
        raise OrderError("invalid", "Order total exceeds the supported range")

    # Create the order and items.
    await cursor.execute(
        f"""
        INSERT INTO orders (customer_id, restaurant_id, total_price_paise)
        VALUES (%s, %s, %s)
        RETURNING {ORDER_COLUMNS}
        """,
        (customer_id, restaurant_id, total_price_paise),
    )
    order = await cursor.fetchone()
    await cursor.executemany(
        """
        INSERT INTO order_items (order_id, menu_item_id, quantity, unit_price_paise)
        VALUES (%(order_id)s, %(menu_item_id)s, %(quantity)s, %(unit_price_paise)s)
        """,
        [{**item, "order_id": order["id"]} for item in items],
    )
    # Record the initial status.
    await cursor.execute(
        """
        INSERT INTO order_status_history (order_id, status, changed_at)
        VALUES (%s, %s, %s)
        """,
        (order["id"], order["status"], order["created_at"]),
    )
    order["items"] = items
    return order


# Deduct stock at current price.
async def deduct_menu_item(
    cursor: AsyncCursor[DictRow], restaurant_id: int, menu_item_id: int, quantity: int
) -> int:
    await cursor.execute(
        """
        UPDATE menu_items
        SET stock = stock - %s
        WHERE id = %s
          AND restaurant_id = %s
          AND is_available
          AND stock >= %s
        RETURNING price_paise
        """,
        (quantity, menu_item_id, restaurant_id, quantity),
    )
    updated_item = await cursor.fetchone()
    if updated_item is not None:
        return updated_item["price_paise"]

    # Explain the rejected deduction.
    await cursor.execute(
        "SELECT is_available FROM menu_items WHERE id = %s AND restaurant_id = %s",
        (menu_item_id, restaurant_id),
    )
    menu_item = await cursor.fetchone()
    if menu_item is None:
        raise OrderError("invalid", "Every item must be on this restaurant's menu")
    if not menu_item["is_available"]:
        raise OrderError("conflict", f"Menu item {menu_item_id} is unavailable")
    raise OrderError("conflict", f"Insufficient inventory for menu item {menu_item_id}")


async def get_order(pool: AsyncConnectionPool, order_id: int) -> DictRow | None:
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(f"SELECT {ORDER_COLUMNS} FROM orders WHERE id = %s", (order_id,))
        order = await cursor.fetchone()
        if order is None:
            return None
        await cursor.execute(
            """
            SELECT menu_item_id, quantity, unit_price_paise
            FROM order_items
            WHERE order_id = %s
            ORDER BY menu_item_id
            """,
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
            f"""
            SELECT {ORDER_COLUMNS}
            FROM orders
            WHERE customer_id = %s
            ORDER BY id DESC
            """,
            (customer_id,),
        )
        return await cursor.fetchall()


# Apply a valid status change.
async def transition_order(
    pool: AsyncConnectionPool, order_id: int, expected: OrderStatus, status: OrderStatus,
    *, events_enabled: bool = False,
) -> DictRow:
    transition_allowed = status in ORDER_TRANSITIONS[expected]
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        order = None
        if transition_allowed:
            # Guard against stale transitions.
            await cursor.execute(
                f"""
                UPDATE orders
                SET status = %s
                WHERE id = %s
                  AND status = %s
                RETURNING {ORDER_COLUMNS}
                """,
                (status, order_id, expected),
            )
            order = await cursor.fetchone()

        if order is None:
            # Explain the rejected transition.
            await cursor.execute("SELECT status FROM orders WHERE id = %s", (order_id,))
            current_order = await cursor.fetchone()
            if current_order is None:
                raise OrderError("missing", "Order not found")
            if not transition_allowed:
                raise OrderError("conflict", f"Cannot transition from {expected} to {status}")
            raise OrderError("conflict", f"Expected status {expected}, found {current_order['status']}")

        if status == "CANCELLED":
            await restore_inventory(cursor, order_id)

            # Refund any paid order.
            await cursor.execute(
                """
                INSERT INTO payment_refunds (payment_id, amount_paise)
                SELECT id, amount_paise
                FROM payments
                WHERE order_id = %s
                """,
                (order_id,),
            )

        if status == "DELIVERED":
            await complete_assignment(cursor, order_id)

        # Append the status event.
        await cursor.execute(
            "INSERT INTO order_status_history (order_id, status) VALUES (%s, %s)",
            (order_id, status),
        )
        if events_enabled:
            await enqueue_status_changed(cursor, order, previous_status=expected)
        return order


# Restore cancelled order stock.
async def restore_inventory(cursor: AsyncCursor[DictRow], order_id: int) -> None:
    # Match the placement lock order.
    await cursor.execute(
        """
        SELECT menu_item_id, quantity
        FROM order_items
        WHERE order_id = %s
        ORDER BY menu_item_id
        """,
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
            """
            SELECT status, changed_at
            FROM order_status_history
            WHERE order_id = %s
            ORDER BY id
            """,
            (order_id,),
        )
        return await cursor.fetchall()
