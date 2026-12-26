import asyncio
from collections import Counter
from uuid import uuid4
from unittest.mock import patch

import httpx2
from psycopg import sql
from psycopg.errors import CheckViolation
from redis.exceptions import ConnectionError

from app.core import delivery_geo
from app.core.db import connect
from app.main import app
from app.workers.rebuild_delivery_geo import reconcile_locations
from tests.test_orders import OrderTestCase
from tests.auth_fixtures import create_account


class DeliveryAssignmentTests(OrderTestCase):
    latitude = -43.2
    longitude = -130.4

    def setUp(self):
        suffix = uuid4().hex
        self.enterContext(patch.multiple(delivery_geo, GEO_KEY=f"test:geo:{suffix}", VERSION_KEY=f"test:versions:{suffix}"))
        super().setUp()
        self.partner_ids = []
        self.addCleanup(self.redis_call, "delete", delivery_geo.GEO_KEY, delivery_geo.VERSION_KEY)
        with connect() as connection:
            connection.execute(
                "UPDATE restaurants SET latitude = %s, longitude = %s WHERE id = %s",
                (self.latitude, self.longitude, self.restaurant_id),
            )

    def delete_fixtures(self):
        with connect() as connection:
            connection.execute(
                "DELETE FROM delivery_assignments WHERE order_id IN (SELECT id FROM orders WHERE customer_id = ANY(%s))",
                (self.customer_ids,),
            )
            connection.execute("DELETE FROM delivery_partners WHERE id = ANY(%s)", (self.partner_ids,))
        super().delete_fixtures()

    def redis_call(self, command, *args):
        return self.client.portal.call(getattr(app.state.redis_client, command), *args)

    def partner(self, latitude_offset=0.0, *, availability="AVAILABLE", stale=False):
        partner = self.client.post(
            "/delivery-partners", json={"name": f"Courier {uuid4().hex}"}, headers=self.admin_headers,
        ).json()
        partner_id = partner["id"]
        self.rider_headers[partner_id] = create_account("DELIVERY_PARTNER", partner_id)[1]
        self.partner_ids.append(partner_id)
        response = self.location(partner_id, latitude_offset)
        self.assertEqual(response.status_code, 200, response.text)
        with connect() as connection:
            connection.execute("UPDATE delivery_partners SET availability = %s WHERE id = %s", (availability, partner_id))
            if stale:
                connection.execute(
                    """
                    UPDATE delivery_partners
                    SET location_updated_at = clock_timestamp() - INTERVAL '2 minutes'
                    WHERE id = %s
                    """,
                    (partner_id,),
                )
        return partner_id

    def location(self, partner_id, latitude_offset):
        return self.client.patch(f"/delivery-partners/{partner_id}/location", json={
            "latitude": self.latitude + latitude_offset, "longitude": self.longitude,
        }, headers=self.rider_headers[partner_id])

    def ready_order(self):
        order = self.place_order()
        for before, after in (("PLACED", "ACCEPTED"), ("ACCEPTED", "PREPARING"), ("PREPARING", "READY")):
            self.transition(order["id"], before, after)
        return order["id"]

    def transition(self, order_id, before, after):
        response = self.client.patch(f"/orders/{order_id}/status", json={
            "expected_status": before, "status": after,
        }, headers=self.status_headers(order_id, after))
        self.assertEqual(response.status_code, 200, response.text)

    def assign(self, order_id):
        return self.client.post(f"/orders/{order_id}/assignment", headers=self.admin_headers)

    def test_expands_past_busy_offline_stale_and_outside_candidates(self):
        self.partner(0.001, availability="BUSY")
        self.partner(0.002, availability="OFFLINE")
        self.partner(0.003, stale=True)
        self.partner(0.16)
        nearest = self.partner(0.105)
        self.partner(0.125)
        order_id = self.ready_order()
        with patch("app.services.delivery_assignments.nearby_ids", wraps=delivery_geo.nearby_ids) as search:
            result = self.assign(order_id)
        self.assertEqual(result.status_code, 201, result.text)
        self.assertEqual(result.json()["partner_id"], nearest)
        self.assertEqual([call.args[-1] for call in search.await_args_list], [5, 10, 15])

    def test_order_preconditions_and_no_eligible_partner(self):
        order_id = self.place_order()["id"]
        self.assertEqual(self.assign(2**63 - 1).status_code, 404)
        self.assertEqual(self.assign(order_id).json()["detail"], "Order must be READY for assignment")
        order_id = self.ready_order()
        self.assertEqual(self.assign(order_id).json()["detail"], "No eligible delivery partner within 15 km")
        with connect() as connection:
            connection.execute(
                "UPDATE restaurants SET latitude = NULL, longitude = NULL WHERE id = %s", (self.restaurant_id,),
            )
        self.assertEqual(self.assign(order_id).json()["detail"], "Restaurant has no coordinates")
        self.assertEqual(self.client.get(f"/orders/{order_id}").json()["status"], "READY")

    def test_redis_outage_uses_durable_location(self):
        partner = self.partner(0.06)
        with patch.object(app.state.redis_client, "geosearch", side_effect=ConnectionError("test outage")), \
             patch.object(app.state.redis_client, "eval", side_effect=ConnectionError("test outage")):
            self.assertEqual(self.location(partner, 0.07).status_code, 200)
            result = self.assign(self.ready_order())
        self.assertEqual(result.status_code, 201, result.text)
        self.assertEqual(result.json()["partner_id"], partner)

    def test_stale_index_distance_and_rebuild(self):
        displaced = self.partner(0.001)
        eligible = self.partner(0.2)
        with connect() as connection:
            for partner_id, offset in ((displaced, 0.2), (eligible, 0.04)):
                connection.execute(
                    "UPDATE delivery_partners SET latitude = %s, location_version = location_version + 1 WHERE id = %s",
                    (self.latitude + offset, partner_id),
                )
        result = self.assign(self.ready_order())
        self.assertEqual(result.status_code, 201, result.text)
        self.assertEqual(result.json()["partner_id"], eligible)
        self.redis_call("delete", delivery_geo.GEO_KEY, delivery_geo.VERSION_KEY)
        self.client.portal.call(reconcile_locations, app.state.redis_client)
        self.assertEqual(self.redis_call("hget", delivery_geo.VERSION_KEY, str(eligible)), "2")
        nearby = self.client.portal.call(delivery_geo.nearby_ids, app.state.redis_client, self.latitude, self.longitude, 5)
        self.assertIn(eligible, nearby)
        self.assertNotIn(displaced, nearby)

    def test_concurrent_locations_publish_out_of_order(self):
        partner = self.partner()
        order_of_publication = []

        async def reverse_publication(redis, partner_id, version, latitude, longitude):
            if version == 2:
                await asyncio.wait_for(newer_written.wait(), timeout=5)
            changed = await delivery_geo.index_location(redis, partner_id, version, latitude, longitude)
            order_of_publication.append((version, changed))
            if version == 3:
                newer_written.set()

        async def send_updates():
            nonlocal newer_written
            newer_written = asyncio.Event()
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://testserver") as client:
                path = f"/delivery-partners/{partner}/location"
                return await asyncio.gather(*(
                    client.patch(path, json={"latitude": self.latitude + offset, "longitude": self.longitude},
                                 headers=self.rider_headers[partner])
                    for offset in (0.01, 0.02)
                ))

        newer_written = None
        with patch("app.api.delivery_partners.index_location", side_effect=reverse_publication):
            responses = self.client.portal.call(send_updates)
        self.assertEqual([response.status_code for response in responses], [200, 200])
        self.assertEqual(order_of_publication, [(3, True), (2, False)])
        self.assertEqual(self.redis_call("hget", delivery_geo.VERSION_KEY, str(partner)), "3")
        _, indexed_latitude = self.redis_call("geopos", delivery_geo.GEO_KEY, str(partner))[0]
        database = self.client.get(f"/delivery-partners/{partner}", headers=self.admin_headers).json()
        self.assertAlmostEqual(indexed_latitude, database["latitude"], places=4)

    def assert_one_assignment(self, order_ids):
        async def send_requests():
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://testserver") as client:
                return await asyncio.gather(*(
                    client.post(f"/orders/{order}/assignment", headers=self.admin_headers) for order in order_ids
                ))

        results = Counter(response.status_code for response in self.client.portal.call(send_requests))
        self.assertEqual(results, {201: 1, 409: len(order_ids) - 1})
        with connect() as connection:
            count, partners = connection.execute(
                """
                SELECT COUNT(*), COUNT(DISTINCT partner_id)
                FROM delivery_assignments
                WHERE order_id = ANY(%s) AND completed_at IS NULL
                """,
                (order_ids,),
            ).fetchone()
        self.assertEqual((count, partners), (1, 1))
        print(f"Assignment race: {len(order_ids)} requests, {len(set(order_ids))} orders, {dict(results)}, zero duplicates")

    def test_orders_compete_for_one_partner(self):
        self.partner()
        self.set_stocks(100, 100)
        self.assert_one_assignment([self.ready_order() for _ in range(8)])

    def test_same_order_competes_for_one_assignment(self):
        self.partner()
        self.partner(0.02)
        self.assert_one_assignment([self.ready_order()] * 8)

    def test_assignment_rollback_and_delivery_completion(self):
        partner = self.partner()
        order_id = self.ready_order()
        with self.reject_write("delivery_assignments", sql.SQL("order_id <> {}").format(sql.Literal(order_id))):
            with self.assertRaises(CheckViolation):
                self.assign(order_id)
        self.assertEqual(self.client.get(f"/delivery-partners/{partner}", headers=self.admin_headers).json()["availability"], "AVAILABLE")
        self.assertEqual(self.assign(order_id).status_code, 201)
        self.assertEqual(self.client.get(f"/delivery-partners/{partner}", headers=self.admin_headers).json()["availability"], "BUSY")
        self.transition(order_id, "READY", "OUT_FOR_DELIVERY")
        reject_completion = sql.SQL("order_id <> {} OR status <> 'DELIVERED'").format(sql.Literal(order_id))
        with self.reject_write("order_status_history", reject_completion), self.assertRaises(CheckViolation):
            self.transition(order_id, "OUT_FOR_DELIVERY", "DELIVERED")
        self.assertEqual(self.client.get(f"/orders/{order_id}").json()["status"], "OUT_FOR_DELIVERY")
        self.assertEqual(self.client.get(f"/delivery-partners/{partner}", headers=self.admin_headers).json()["availability"], "BUSY")
        self.transition(order_id, "OUT_FOR_DELIVERY", "DELIVERED")
        self.assertEqual(self.client.get(f"/delivery-partners/{partner}", headers=self.admin_headers).json()["availability"], "AVAILABLE")
        with connect() as connection:
            completed_at = connection.execute(
                "SELECT completed_at FROM delivery_assignments WHERE order_id = %s", (order_id,),
            ).fetchone()[0]
        self.assertIsNotNone(completed_at)
        self.assertEqual(self.assign(self.ready_order()).json()["partner_id"], partner)
