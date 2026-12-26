import asyncio
import os
import unittest
from threading import Event
from time import time
from unittest.mock import patch
from uuid import uuid4

import httpx2
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY
from redis.exceptions import ConnectionError
from starlette.websockets import WebSocketDisconnect

from app.core import delivery_geo
from app.core.auth import issue_token
from app.core.db import connect
from app.core.tracking_pubsub import publish_tracking_change, tracking_channel
from app.main import app
from app.services.delivery_tracking import read_tracking
from tests.auth_fixtures import create_account
from tests.test_pool import wait_until


class DeliveryTrackingTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "DELIVERY_TRACKING_ENABLED": "true",
            "DELIVERY_TRACKING_REFRESH_SECONDS": "1",
            "KAFKA_ORDER_EVENTS_ENABLED": "false",
        }))
        token = uuid4().hex
        self.enterContext(patch.multiple(
            delivery_geo, GEO_KEY=f"test:tracking:geo:{token}", VERSION_KEY=f"test:tracking:versions:{token}",
        ))
        self.client = self.enterContext(TestClient(
            app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000),
            backend_options={"loop_factory": asyncio.SelectorEventLoop},
        ))
        self.redis = app.state.redis_client
        self.addCleanup(self.client.portal.call, self.redis.delete, delivery_geo.GEO_KEY, delivery_geo.VERSION_KEY)
        with connect() as connection:
            self.customer_id = connection.execute(
                "INSERT INTO customers (name, email) VALUES ('Tracking fixture', %s) RETURNING id",
                (f"{token}@dispatch.example",),
            ).fetchone()[0]
            self.restaurant_id = connection.execute(
                "INSERT INTO restaurants (name, cuisine) VALUES (%s, 'Indian') RETURNING id", (token,),
            ).fetchone()[0]
            self.order_id, self.inactive_order = [
                connection.execute(
                    """
                    INSERT INTO orders (customer_id, restaurant_id, status, total_price_paise)
                    VALUES (%s, %s, 'READY', 10000) RETURNING id
                    """,
                    (self.customer_id, self.restaurant_id),
                ).fetchone()[0]
                for _ in range(2)
            ]
            self.partner_id, self.unrelated_partner = [
                connection.execute(
                    """
                    INSERT INTO delivery_partners
                        (name, availability, latitude, longitude, location_updated_at, location_version)
                    VALUES ('Tracking fixture', %s, 12, 77, clock_timestamp(), 1) RETURNING id
                    """,
                    (availability,),
                ).fetchone()[0]
                for availability in ("BUSY", "AVAILABLE")
            ]
            connection.execute(
                "INSERT INTO delivery_assignments (order_id, partner_id) VALUES (%s, %s)",
                (self.order_id, self.partner_id),
            )
        self.addCleanup(self.delete_fixtures)
        self.client.headers.update(create_account("CUSTOMER", self.customer_id)[1])
        self.riders = {
            partner_id: create_account("DELIVERY_PARTNER", partner_id)[1]
            for partner_id in (self.partner_id, self.unrelated_partner)
        }
        self.path = f"/orders/{self.order_id}/tracking"
        self.channel = tracking_channel(self.order_id)

    def delete_fixtures(self):
        with connect() as connection:
            order_ids = [self.order_id, self.inactive_order]
            connection.execute("DELETE FROM delivery_assignments WHERE order_id = %s", (self.order_id,))
            connection.execute("DELETE FROM order_status_history WHERE order_id = ANY(%s)", (order_ids,))
            connection.execute("DELETE FROM orders WHERE id = ANY(%s)", (order_ids,))
            connection.execute("DELETE FROM delivery_partners WHERE id = ANY(%s)", ([self.partner_id, self.unrelated_partner],))
            connection.execute("DELETE FROM restaurants WHERE id = %s", (self.restaurant_id,))
            connection.execute("DELETE FROM customers WHERE id = %s", (self.customer_id,))

    def update_location(self, latitude, partner_id=None):
        partner_id = partner_id or self.partner_id
        response = self.client.patch(f"/delivery-partners/{partner_id}/location", json={
            "latitude": latitude, "longitude": 77,
        }, headers=self.riders[partner_id])
        self.assertEqual(response.status_code, 200, response.text)

    def change_status(self, previous, status):
        response = self.client.patch(f"/orders/{self.order_id}/status", json={
            "expected_status": previous, "status": status,
        }, headers=self.riders[self.partner_id])
        self.assertEqual(response.status_code, 200, response.text)

    def subscriber_count(self):
        return self.client.portal.call(self.redis.pubsub_numsub, self.channel)[0][1]

    def websocket(self, path=None, **kwargs):
        path = path or self.path
        session = self.client.post(f"{path}/session")
        headers = kwargs.pop("headers", {})
        if session.status_code == 204:
            headers = {"Cookie": f"dispatch_tracking={session.cookies['dispatch_tracking']}", **headers}
        return self.client.websocket_connect(f"ws://127.0.0.1{path}", headers=headers, **kwargs)

    def test_websocket_authentication_ownership_and_expiry(self):
        url = f"ws://127.0.0.1{self.path}"
        # An API bearer token is insufficient to open a tracking socket.
        with self.assertRaises(WebSocketDisconnect) as missing:
            with self.client.websocket_connect(url):
                self.fail("Socket accepted without a tracking cookie")
        self.assertEqual(missing.exception.code, 4401)
        other = self.client.post(
            f"{self.path}/session", headers=self.riders[self.unrelated_partner],
        )
        self.assertEqual(other.status_code, 403)
        with connect() as connection:
            (account_id,) = connection.execute(
                "SELECT id FROM user_accounts WHERE customer_id = %s", (self.customer_id,),
            ).fetchone()
        wrong, _ = issue_token(
            app.state.auth, account_id, tracking_order_id=self.inactive_order, access_expires=int(time()) + 10,
        )
        with self.assertRaises(WebSocketDisconnect) as mismatched:
            with self.client.websocket_connect(url, headers={"Cookie": f"dispatch_tracking={wrong}"}):
                self.fail("Socket accepted another order's cookie")
        self.assertEqual(mismatched.exception.code, 4401)
        short, _ = issue_token(
            app.state.auth, account_id, tracking_order_id=self.order_id, access_expires=int(time()) + 3,
        )
        with self.client.websocket_connect(url, headers={"Cookie": f"dispatch_tracking={short}"}) as socket:
            self.assertEqual(socket.receive_json()["type"], "snapshot")
            with self.assertRaises(WebSocketDisconnect) as expired:
                socket.receive_json()
        self.assertEqual(expired.exception.code, 4401)
        self.assertTrue(wait_until(lambda: self.subscriber_count() == 0))

    def test_snapshots_missing_inactive_and_local_boundary(self):
        response = self.client.get(self.path)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["partner_id"], self.partner_id)
        self.assertEqual(response.json()["location_version"], 1)
        with self.websocket() as websocket:
            self.assertEqual(websocket.receive_json(), {"type": "snapshot", "tracking": response.json()})

        for order_id, http_code, close_code in (
            (2**63 - 1, 404, 4401), (self.inactive_order, 409, 4409),
        ):
            path = f"/orders/{order_id}/tracking"
            self.assertEqual(self.client.get(path).status_code, http_code)
            with self.assertRaises(WebSocketDisconnect) as error:
                with self.websocket(path) as websocket:
                    websocket.receive_json()
            self.assertEqual(error.exception.code, close_code)

        for headers in ({"Origin": "http://example.com"}, {"Host": "example.com"}):
            self.assertEqual(self.client.get(self.path, headers=headers).status_code, 403)
            with self.assertRaises(WebSocketDisconnect) as denied:
                with self.websocket(headers=headers):
                    self.fail("Nonlocal host or origin was allowed")
            self.assertEqual(denied.exception.code, 1008)

        async def remote_request():
            transport = httpx2.ASGITransport(app=app, client=("203.0.113.4", 50000))
            async with httpx2.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
                return await client.get(self.path, headers={
                    "Authorization": self.client.headers["Authorization"], "X-Forwarded-For": "127.0.0.1",
                })

        self.assertEqual(self.client.portal.call(remote_request).status_code, 403)
        with patch.object(app.state, "delivery_tracking_enabled", False):
            self.assertEqual(self.client.get(self.path).status_code, 404)

    def test_multiple_subscribers_and_disconnect_cleanup(self):
        def active():
            return REGISTRY.get_sample_value("dispatch_tracking_connections")

        before = active()
        with self.websocket() as first, self.websocket() as second:
            first.receive_json()
            second.receive_json()
            self.assertEqual(self.subscriber_count(), 2)
            self.assertEqual(active(), before + 2)
            with patch.object(self.redis, "publish", wraps=self.redis.publish) as publish:
                self.update_location(18, partner_id=self.unrelated_partner)
                publish.assert_not_called()
                self.update_location(13)
                publish.assert_called_once_with(self.channel, "changed")
            first_update, second_update = first.receive_json(), second.receive_json()
            self.assertEqual(first_update, second_update)
            self.assertEqual(first_update["type"], "update")
            self.assertEqual(first_update["tracking"]["latitude"], 13)
            self.assertEqual(first_update["tracking"]["location_version"], 2)
        self.assertTrue(wait_until(lambda: self.subscriber_count() == 0 and active() == before))

    def test_update_committed_between_snapshot_read_and_send(self):
        snapshot_read = Event()
        release = asyncio.Event()

        async def pause_first_read(pool, order_id):
            snapshot = await read_tracking(pool, order_id)
            if not snapshot_read.is_set():
                snapshot_read.set()
                await asyncio.wait_for(release.wait(), 5)
            return snapshot

        with patch("app.api.delivery_tracking.read_tracking", side_effect=pause_first_read):
            with self.websocket() as websocket:
                self.assertTrue(snapshot_read.wait(5))
                self.update_location(13)
                self.client.portal.call(release.set)
                self.assertEqual(websocket.receive_json()["tracking"]["location_version"], 1)
                self.assertEqual(websocket.receive_json()["tracking"]["location_version"], 2)

    def test_out_of_order_notifications_and_reconnect(self):
        async def delay_first_notification(redis, order_id):
            if not waiting.is_set():
                waiting.set()
                await asyncio.wait_for(release.wait(), 5)
            await publish_tracking_change(redis, order_id)

        async def send_locations():
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://testserver",
                headers=self.riders[self.partner_id],
            ) as client:
                path = f"/delivery-partners/{self.partner_id}/location"
                delayed = asyncio.create_task(client.patch(path, json={"latitude": 12.1, "longitude": 77}))
                await asyncio.wait_for(waiting.wait(), 5)
                latest = await client.patch(path, json={"latitude": 12.2, "longitude": 77})
                release.set()
                return [await delayed, latest]

        waiting, release = asyncio.Event(), asyncio.Event()
        with patch.object(app.state, "delivery_tracking_refresh_seconds", 10), self.websocket() as websocket:
            websocket.receive_json()
            with patch("app.api.delivery_partners.publish_tracking_change", side_effect=delay_first_notification):
                responses = self.client.portal.call(send_locations)
                self.assertEqual([response.status_code for response in responses], [200, 200])
            self.assertEqual(websocket.receive_json()["tracking"]["location_version"], 3)
            self.update_location(12.3)
            self.assertEqual(websocket.receive_json()["tracking"]["location_version"], 4)
        self.update_location(12.4)
        with self.websocket() as websocket:
            self.assertEqual(websocket.receive_json()["tracking"]["location_version"], 5)

    def test_redis_outage_and_missing_end_notification_reconcile(self):
        with patch.object(self.redis, "pubsub", side_effect=ConnectionError("test outage")), \
             patch.object(self.redis, "publish", side_effect=ConnectionError("test outage")):
            with self.websocket() as websocket:
                self.assertEqual(websocket.receive_json()["type"], "snapshot")
                self.update_location(13)
                self.assertEqual(self.client.get(self.path).json()["location_version"], 2)
                self.assertEqual(websocket.receive_json()["tracking"]["location_version"], 2)
                self.change_status("READY", "OUT_FOR_DELIVERY")
                self.change_status("OUT_FOR_DELIVERY", "DELIVERED")
                # Polling may see the intermediate status if it checks before delivery.
                message = websocket.receive_json()
                if message["type"] == "update":
                    self.assertEqual(message["tracking"]["order_status"], "OUT_FOR_DELIVERY")
                    message = websocket.receive_json()
                self.assertEqual(message, {"type": "ended", "order_id": self.order_id, "order_status": "DELIVERED"})
                with self.assertRaises(WebSocketDisconnect) as closed:
                    websocket.receive_json()
                self.assertEqual(closed.exception.code, 1000)
        self.assertEqual(self.client.get(self.path).status_code, 409)

    def test_live_status_and_completion_stop_notifications(self):
        with self.websocket() as websocket:
            websocket.receive_json()
            self.change_status("READY", "OUT_FOR_DELIVERY")
            self.assertEqual(websocket.receive_json()["tracking"]["order_status"], "OUT_FOR_DELIVERY")
            self.change_status("OUT_FOR_DELIVERY", "DELIVERED")
            self.assertEqual(websocket.receive_json()["type"], "ended")
        self.assertTrue(wait_until(lambda: self.subscriber_count() == 0))
        with patch.object(self.redis, "publish", wraps=self.redis.publish) as publish:
            self.update_location(18)
            publish.assert_not_called()

    def test_slow_socket_does_not_hold_location_request_or_subscription(self):
        entered_send = Event()

        async def stall_send(_websocket, _message):
            entered_send.set()
            await asyncio.Event().wait()

        with patch("app.api.delivery_tracking.send_tracking", side_effect=stall_send):
            with self.websocket():
                self.assertTrue(entered_send.wait(5))
                self.update_location(15)
                self.assertEqual(self.client.get(self.path).json()["latitude"], 15)
        self.assertTrue(wait_until(lambda: self.subscriber_count() == 0))
