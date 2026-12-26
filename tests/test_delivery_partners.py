import asyncio
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from unittest.mock import patch
from uuid import uuid4

import httpx2
from fastapi.testclient import TestClient
from psycopg.errors import CheckViolation

from app.core import delivery_geo
from app.core.db import connect
from app.main import app
from tests.auth_fixtures import create_account, delete_account
from tests.test_pool import wait_until


class DeliveryPartnerTests(unittest.TestCase):
    def setUp(self):
        suffix = uuid4().hex
        self.enterContext(patch.multiple(delivery_geo, GEO_KEY=f"test:geo:{suffix}", VERSION_KEY=f"test:versions:{suffix}"))
        self.client = self.enterContext(
            TestClient(app, backend_options={"loop_factory": asyncio.SelectorEventLoop})
        )
        admin_id, self.admin_headers = create_account("ADMIN")
        self.addCleanup(delete_account, admin_id)
        self.client.headers.update(self.admin_headers)
        self.riders = {}
        self.addCleanup(
            self.client.portal.call, app.state.redis_client.delete, delivery_geo.GEO_KEY, delivery_geo.VERSION_KEY,
        )

    def register(self):
        name = f"Test courier {uuid4().hex}"
        response = self.client.post("/delivery-partners", json={"name": f" {name} "})
        self.assertEqual(response.status_code, 201, response.text)
        partner = response.json()
        self.riders[partner["id"]] = create_account("DELIVERY_PARTNER", partner["id"])[1]
        self.addCleanup(self.delete_partner, partner["id"])
        self.assertEqual(partner["name"], name)
        return partner

    def patch_partner(self, path, **kwargs):
        partner_id = int(path.split("/")[2])
        headers = {**self.riders.get(partner_id, self.admin_headers), **kwargs.pop("headers", {})}
        return self.client.patch(path, headers=headers, **kwargs)

    def delete_partner(self, partner_id):
        with connect() as connection:
            connection.execute("DELETE FROM delivery_partners WHERE id = %s", (partner_id,))

    def test_registration_list_and_retrieval(self):
        first, second = self.register(), self.register()
        for partner in (first, second):
            partner_id = partner["id"]
            self.assertEqual(partner["availability"], "OFFLINE")
            self.assertIsNone(partner["latitude"])
            self.assertIsNone(partner["longitude"])
            self.assertIsNone(partner["location_updated_at"])
            detail = self.client.get(f"/delivery-partners/{partner_id}")
            self.assertEqual(detail.status_code, 200)
            self.assertEqual(detail.json(), partner)

        response = self.client.get("/delivery-partners")
        self.assertEqual(response.status_code, 200)
        ids = [row["id"] for row in response.json()]
        self.assertEqual(ids, sorted(ids))
        self.assertIn(first["id"], ids)
        self.assertIn(second["id"], ids)
        for body in (
            {"name": " "}, {"name": "x" * 151}, {"name": "Nul\0byte"},
            {"name": "Courier", "availability": "BUSY"},
        ):
            self.assertEqual(self.client.post("/delivery-partners", json=body).status_code, 422)

    def test_availability_transitions(self):
        partner_id = self.register()["id"]
        path = f"/delivery-partners/{partner_id}/availability"
        for target in ("AVAILABLE", "AVAILABLE", "OFFLINE"):
            response = self.patch_partner(path, json={"availability": target})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["availability"], target)

    def test_clients_cannot_set_or_clear_busy(self):
        partner_id = self.register()["id"]
        path = f"/delivery-partners/{partner_id}/availability"
        for target in ("BUSY", "UNKNOWN"):
            self.assertEqual(self.patch_partner(path, json={"availability": target}).status_code, 422)
        with connect() as connection:
            connection.execute("UPDATE delivery_partners SET availability = 'BUSY' WHERE id = %s", (partner_id,))
        for target in ("AVAILABLE", "OFFLINE"):
            self.assertEqual(self.patch_partner(path, json={"availability": target}).status_code, 409)
        self.assertEqual(self.client.get(f"/delivery-partners/{partner_id}").json()["availability"], "BUSY")

    def test_location_replaces_previous_point_and_uses_database_time(self):
        partner = f"/delivery-partners/{self.register()['id']}"
        with connect() as connection:
            before = connection.execute("SELECT clock_timestamp()").fetchone()[0]
            for latitude, longitude in ((12.3456, 77.1234), (-85.05112878, 180)):
                response = self.patch_partner(
                    f"{partner}/location", json={"latitude": latitude, "longitude": longitude},
                )
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["latitude"], latitude)
                self.assertEqual(response.json()["longitude"], longitude)
                timestamp = datetime.fromisoformat(response.json()["location_updated_at"])
                after = connection.execute("SELECT clock_timestamp()").fetchone()[0]
                self.assertLessEqual(before, timestamp)
                self.assertLessEqual(timestamp, after)
                before = after
        self.assertEqual(self.client.get(partner).json(), response.json())

    def test_invalid_location_leaves_partner_unchanged(self):
        partner = self.register()
        path = f"/delivery-partners/{partner['id']}"
        for change in (
            {"latitude": 85.05112879, "longitude": 0},
            {"latitude": 0, "longitude": -180.000001},
            {"latitude": 12},
            {"latitude": "12", "longitude": 77},
            {"latitude": True, "longitude": 77},
            {"latitude": 12, "longitude": 77, "location_updated_at": "2030-01-01T00:00:00Z"},
        ):
            with self.subTest(change=change):
                self.assertEqual(self.patch_partner(f"{path}/location", json=change).status_code, 422)
        response = self.patch_partner(
            f"{path}/location", content='{"latitude":1e999,"longitude":0}',
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.client.get(path).json(), partner)

    def test_missing_partner_returns_404(self):
        partner = f"/delivery-partners/{2**63 - 1}"
        self.assertEqual(self.client.get(partner).status_code, 404)
        self.assertEqual(self.patch_partner(f"{partner}/availability", json={"availability": "AVAILABLE"}).status_code, 403)
        self.assertEqual(self.patch_partner(f"{partner}/location", json={"latitude": 12, "longitude": 77}).status_code, 403)

    def test_concurrent_availability_requests_observe_committed_busy(self):
        partner_id = self.register()["id"]
        path = f"/delivery-partners/{partner_id}"
        response = self.patch_partner(f"{path}/availability", json={"availability": "AVAILABLE"})
        self.assertEqual(response.status_code, 200)

        async def pool_pids():
            pool = app.state.db_pool
            async with pool.connection() as first, pool.connection() as second:
                return [first.info.backend_pid, second.info.backend_pid]

        async def send_updates():
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://testserver",
            ) as client:
                return await asyncio.gather(*(
                    client.patch(f"{path}/availability", json={"availability": target}, headers=self.riders[partner_id])
                    for target in ("AVAILABLE", "OFFLINE")
                ))

        pids = self.client.portal.call(pool_pids)
        with ThreadPoolExecutor(max_workers=1) as executor:
            with connect() as assignment, connect() as monitor:
                monitor.autocommit = True
                # Simulate the future assignment writer holding the row lock.
                assignment.execute(
                    "UPDATE delivery_partners SET availability = 'BUSY' WHERE id = %s", (partner_id,),
                )
                pending = executor.submit(self.client.portal.call, send_updates)

                def both_updates_waiting():
                    return monitor.execute(
                        """
                        SELECT COUNT(*)
                        FROM pg_stat_activity
                        WHERE pid = ANY(%s) AND wait_event_type = 'Lock'
                        """,
                        (pids,),
                    ).fetchone()[0] == 2

                self.assertTrue(wait_until(both_updates_waiting), "Both requests must wait for the row lock")
            self.assertEqual([response.status_code for response in pending.result(timeout=5)], [409, 409])
        self.assertEqual(self.client.get(path).json()["availability"], "BUSY")

    def test_database_constraints_on_partner_and_restaurant_coordinates(self):
        partner_id = self.register()["id"]
        with connect() as connection:
            restaurant_id = connection.execute(
                "INSERT INTO restaurants (name, cuisine) VALUES (%s, 'Indian') RETURNING id",
                (f"Coordinate fixture {uuid4().hex}",),
            ).fetchone()[0]
            for statement, entity_id in (
                ("UPDATE restaurants SET latitude = 12 WHERE id = %s", restaurant_id),
                ("UPDATE restaurants SET latitude = 90, longitude = 77 WHERE id = %s", restaurant_id),
                ("UPDATE delivery_partners SET latitude = 12, longitude = 77 WHERE id = %s", partner_id),
                ("UPDATE delivery_partners SET availability = 'UNKNOWN' WHERE id = %s", partner_id),
            ):
                with self.assertRaises(CheckViolation), connection.transaction():
                    connection.execute(statement, (entity_id,))
            connection.execute(
                "UPDATE restaurants SET latitude = 12.3456, longitude = 77.1234 WHERE id = %s",
                (restaurant_id,),
            )
            connection.rollback()
