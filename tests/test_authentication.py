from hashlib import sha256
from uuid import uuid4

import httpx2
from redis.exceptions import ConnectionError
from unittest.mock import patch

from app.core.auth import AuthSettings, issue_token, verify_password
from app.core.db import connect
from app.main import app
from tests.auth_fixtures import create_account
from tests.test_orders import OrderTestCase


class AuthenticationTests(OrderTestCase):
    def test_register_login_protected_request_and_no_public_role_escalation(self):
        email = f"register-{uuid4().hex}@example.com"
        password = f"fixture-{uuid4().hex}"
        ip = f"2001:db8::{uuid4().hex[:4]}:{uuid4().hex[:4]}"
        body = {"name": "Customer fixture", "email": email.upper(), "password": password}

        async def exercise():
            transport = httpx2.ASGITransport(app=app, client=(ip, 10000))
            async with httpx2.AsyncClient(transport=transport, base_url="http://testserver") as client:
                escalated = await client.post("/auth/register", json={**body, "role": "ADMIN"})
                self.assertEqual(escalated.status_code, 422)
                self.assertNotIn(password, escalated.text)
                created = await client.post("/auth/register", json=body)
                self.assertEqual(created.status_code, 201, created.text)
                account = created.json()
                self.assertEqual(account["role"], "CUSTOMER")
                self.customer_ids.append(account["customer_id"])
                duplicate = await client.post("/auth/register", json=body)
                self.assertEqual(duplicate.status_code, 409)
                credentials = {"email": email, "password": password}
                wrong = await client.post("/auth/login", json={**credentials, "password": "wrong"})
                self.assertEqual(wrong.status_code, 401)
                response = await client.post("/auth/login", json=credentials)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                self.assertEqual(response.json()["account"], account)
                self.assertNotIn("password_hash", response.json()["account"])
                token = response.json()["access_token"]
                owned = await client.get(f"/customers/{account['customer_id']}/orders",
                                         headers={"Authorization": f"Bearer {token}"})
                self.assertEqual((owned.status_code, owned.json()), (200, []))

        try:
            self.client.portal.call(exercise)
            with connect() as connection:
                (encoded,) = connection.execute(
                    "SELECT password_hash FROM user_accounts WHERE email = %s", (email,),
                ).fetchone()
            self.assertTrue(encoded.startswith("$argon2id$") and verify_password(encoded, password))
        finally:
            self.clear_limits(ip, email)

    def clear_limits(self, ip, email):
        self.client.portal.call(
            app.state.redis_client.delete, f"dispatch:rate-limit:auth:ip:{ip}",
            f"dispatch:rate-limit:auth:email:{sha256(email.encode()).hexdigest()}",
        )

    def test_login_throttling_and_redis_failure(self):
        email = f"unknown-{uuid4().hex}@example.com"
        ip = f"2001:db8::{uuid4().hex[:4]}:{uuid4().hex[:4]}"

        async def exercise():
            transport = httpx2.ASGITransport(app=app, client=(ip, 10000))
            async with httpx2.AsyncClient(transport=transport, base_url="http://testserver") as client:
                body = {"email": email, "password": "not a valid password"}
                statuses = [(await client.post("/auth/login", json=body)).status_code for _ in range(5)]
                self.assertEqual(statuses, [401] * 5)
                limited = await client.post("/auth/login", json=body)
                self.assertEqual(limited.status_code, 429)
                self.assertGreater(int(limited.headers["Retry-After"]), 0)
                with patch.object(app.state.redis_client, "eval", side_effect=ConnectionError("test outage")):
                    self.assertEqual((await client.post("/auth/login", json=body)).status_code, 503)
                    own = await client.get(
                        f"/customers/{self.customer_ids[0]}/orders", headers=self.customer_headers[self.customer_ids[0]],
                    )
                    self.assertEqual(own.status_code, 200)

        try:
            self.client.portal.call(exercise)
        finally:
            self.clear_limits(ip, email)

    def test_missing_invalid_and_expired_tokens(self):
        customer = self.customer_ids[0]
        path = f"/customers/{customer}/orders"
        with connect() as connection:
            (account_id,) = connection.execute("SELECT id FROM user_accounts WHERE customer_id = %s", (customer,)).fetchone()
        settings = app.state.auth
        expired, _ = issue_token(AuthSettings(settings.secret, -1, False), account_id)
        wrong, _ = issue_token(AuthSettings(bytes(32), 900, False), account_id)
        for value in ("", "Bearer malformed", f"Bearer {expired}", f"Bearer {wrong}"):
            response = self.client.get(path, headers={"Authorization": value})
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.headers["WWW-Authenticate"], "Bearer")

    def test_cross_customer_access_and_idempotency_isolation(self):
        first, second = self.customer_ids
        payload = self.order_payload()
        del payload["customer_id"]
        key = {"Idempotency-Key": "same-key"}
        one = self.client.post("/orders", json=payload, headers=key)
        second_headers = {**self.customer_headers[second], **key}
        self.assertEqual(self.client.post("/orders", json={**payload, "customer_id": first},
                                         headers=second_headers).status_code, 403)
        two = self.client.post("/orders", json=payload, headers=second_headers)
        self.assertEqual([one.status_code, two.status_code], [201, 201])
        self.assertNotEqual(one.json()["id"], two.json()["id"])
        self.assertEqual(self.client.post("/orders", json=payload, headers=second_headers).json(), two.json())
        for suffix in ("", "/history"):
            self.assertEqual(self.client.get(f"/orders/{one.json()['id']}{suffix}", headers=second_headers).status_code, 404)
        for suffix in ("/cart", "/orders"):
            self.assertEqual(self.client.get(f"/customers/{first}{suffix}", headers=second_headers).status_code, 403)
        self.assertEqual(self.client.post(f"/customers/{first}/cart/checkout", json={"payment_outcome": "SUCCESS"},
                                          headers=second_headers).status_code, 403)

    def test_restaurant_rider_and_admin_permissions(self):
        order_id = self.place_order()["id"]
        with connect() as connection:
            other_restaurant = connection.execute(
                "INSERT INTO restaurants (name, cuisine) VALUES ('Other fixture', 'Indian') RETURNING id"
            ).fetchone()[0]
            other_rider = connection.execute(
                "INSERT INTO delivery_partners (name) VALUES ('Other fixture') RETURNING id"
            ).fetchone()[0]

        def cleanup():
            with connect() as connection:
                connection.execute("DELETE FROM restaurants WHERE id = %s", (other_restaurant,))
                connection.execute("DELETE FROM delivery_partners WHERE id = %s", (other_rider,))

        self.addCleanup(cleanup)
        foreign_restaurant = create_account("RESTAURANT", other_restaurant)[1]
        foreign_rider = create_account("DELIVERY_PARTNER", other_rider)[1]
        status_path = f"/orders/{order_id}/status"
        accepted = {"expected_status": "PLACED", "status": "ACCEPTED"}
        self.assertEqual(self.client.patch(status_path, json=accepted, headers=foreign_restaurant).status_code, 404)
        self.assertEqual(self.client.patch(status_path, json=accepted).status_code, 403)
        self.assertEqual(self.client.post(f"/orders/{order_id}/assignment").status_code, 403)
        self.assertEqual(self.client.get("/delivery-partners", headers=foreign_rider).status_code, 403)
        self.assertEqual(self.client.post("/delivery-partners", json={"name": "Forbidden"}).status_code, 403)
        for before, after in (("PLACED", "ACCEPTED"), ("ACCEPTED", "PREPARING"), ("PREPARING", "READY")):
            result = self.client.patch(status_path, json={"expected_status": before, "status": after},
                                       headers=self.restaurant_headers)
            self.assertEqual(result.status_code, 200)
        pickup = {"expected_status": "READY", "status": "OUT_FOR_DELIVERY"}
        self.assertEqual(self.client.patch(status_path, json=pickup, headers=foreign_rider).status_code, 404)
        self.attach_rider(order_id)
        rider, credentials = next(iter(self.rider_headers.items()))
        for suffix, payload in (("location", {"latitude": 12, "longitude": 77}),
                                ("availability", {"availability": "OFFLINE"})):
            self.assertEqual(self.client.patch(f"/delivery-partners/{rider}/{suffix}", json=payload,
                                               headers=foreign_rider).status_code, 403)
        self.assertEqual(self.client.patch(status_path, json=pickup, headers=credentials).status_code, 200)
        delivery = {"expected_status": "OUT_FOR_DELIVERY", "status": "DELIVERED"}
        for actor, status in ((foreign_rider, 404), (self.admin_headers, 403), (credentials, 200)):
            self.assertEqual(self.client.patch(status_path, json=delivery, headers=actor).status_code, status)
