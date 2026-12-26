from app.core.db import connect
from tests.auth_fixtures import create_account
from tests.test_orders import OrderTestCase


class WorkspaceTests(OrderTestCase):
    def test_workspace_lists_require_their_own_roles(self):
        for path in ("/restaurant/orders", "/delivery-partners/me/assignment", "/admin/orders"):
            self.assertEqual(self.client.get(path, headers={"Authorization": ""}).status_code, 401)
            self.assertEqual(self.client.get(path).status_code, 403)

    def test_restaurant_orders_and_rider_assignment_are_scoped(self):
        order = self.place_order()
        self.assertEqual(self.client.get("/restaurant/orders", headers=self.admin_headers).status_code, 403)
        listed = self.client.get("/restaurant/orders", headers=self.restaurant_headers).json()
        self.assertEqual([row["id"] for row in listed], [order["id"]])
        self.assertEqual(sum(row["quantity"] for row in listed[0]["items"]), 5)
        with connect() as connection:
            restaurant = connection.execute(
                "INSERT INTO restaurants (name, cuisine) VALUES ('Other kitchen', 'Indian') RETURNING id"
            ).fetchone()[0]
            rider = connection.execute(
                "INSERT INTO delivery_partners (name) VALUES ('Other rider') RETURNING id",
            ).fetchone()[0]

        def cleanup():
            with connect() as connection:
                connection.execute("DELETE FROM restaurants WHERE id = %s", (restaurant,))
                connection.execute("DELETE FROM delivery_partners WHERE id = %s", (rider,))

        self.addCleanup(cleanup)
        other_kitchen = create_account("RESTAURANT", restaurant)[1]
        other_rider = create_account("DELIVERY_PARTNER", rider)[1]
        self.assertEqual(self.client.get("/restaurant/orders", headers=other_kitchen).json(), [])
        self.attach_rider(order["id"])
        own = self.status_headers(order["id"], "OUT_FOR_DELIVERY")
        assignment = self.client.get("/delivery-partners/me/assignment", headers=own)
        self.assertEqual(assignment.status_code, 200)
        self.assertEqual(assignment.json()["id"], order["id"])
        self.assertIsNone(self.client.get("/delivery-partners/me/assignment", headers=other_rider).json())
        with connect() as connection:
            connection.execute("UPDATE delivery_assignments SET completed_at = clock_timestamp() WHERE order_id = %s", (order["id"],))
        self.assertIsNone(self.client.get("/delivery-partners/me/assignment", headers=own).json())
        admin = self.client.get("/admin/orders", headers=self.admin_headers)
        self.assertEqual(admin.status_code, 200)
        self.assertIn(order["id"], [row["id"] for row in admin.json()])
