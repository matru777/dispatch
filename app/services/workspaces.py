from psycopg.rows import dict_row


async def list_orders(pool, *, restaurant_id: int | None = None, partner_id: int | None = None):
    async with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(
            """
            SELECT orders.id, orders.status, orders.total_price_paise, orders.created_at,
                   restaurant.name AS restaurant_name, restaurant.latitude AS pickup_latitude,
                   restaurant.longitude AS pickup_longitude, partner.name AS partner_name,
                   assignment.assigned_at, assignment.completed_at,
                   COALESCE((
                       SELECT jsonb_agg(jsonb_build_object(
                           'menu_item_id', item.menu_item_id, 'name', menu.name,
                           'quantity', item.quantity, 'unit_price_paise', item.unit_price_paise
                       ) ORDER BY item.menu_item_id)
                       FROM order_items AS item
                       JOIN menu_items AS menu ON menu.id = item.menu_item_id
                       WHERE item.order_id = orders.id
                   ), '[]'::jsonb) AS items
            FROM orders
            JOIN restaurants AS restaurant ON restaurant.id = orders.restaurant_id
            LEFT JOIN delivery_assignments AS assignment ON assignment.order_id = orders.id
            LEFT JOIN delivery_partners AS partner ON partner.id = assignment.partner_id
            WHERE (%(restaurant)s::bigint IS NULL OR orders.restaurant_id = %(restaurant)s)
              AND (%(partner)s::bigint IS NULL OR (
                  assignment.partner_id = %(partner)s AND assignment.completed_at IS NULL
              ))
            ORDER BY (orders.status IN ('DELIVERED', 'CANCELLED')), orders.created_at DESC, orders.id DESC
            LIMIT 100
            """,
            {"restaurant": restaurant_id, "partner": partner_id},
        )
        return await cursor.fetchall()
