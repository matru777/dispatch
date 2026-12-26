"""Run concurrency and recovery probes against a disposable Dispatch Compose project."""

import argparse
import asyncio
import json
import os
import subprocess
import time
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

import httpx2


class Runtime:
    def __init__(self, args):
        self.compose_command = [
            "docker", "compose", "-p", args.project, "--env-file", str(args.env_file),
            "-f", "compose.yaml", "-f", "compose.runtime.yaml",
            "--profile", "kafka", "--profile", "balanced",
        ]
        self.base_url = args.url.rstrip("/") + "/api"
        self.client = httpx2.Client(base_url=self.base_url, timeout=8, trust_env=False)

    def compose(self, *args, stdin=None, env=None):
        result = subprocess.run(
            [*self.compose_command, *args], input=stdin, env=env,
            text=True, capture_output=True, timeout=110,
        )
        if result.returncode:
            raise RuntimeError(f"Compose {args[0]} failed: {result.stderr.strip()}")
        return result.stdout.strip()

    def sql(self, query):
        return self.compose(
            "exec", "-T", "db", "sh", "-ec",
            'exec psql -X -qAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"',
            stdin=query,
        )

    def offsets(self):
        return sorted(self.compose(
            "exec", "-T", "kafka", "/opt/kafka/bin/kafka-get-offsets.sh",
            "--bootstrap-server", "kafka:29092", "--topic", "dispatch.order.events",
        ).splitlines())

    def login(self, account):
        response = self.client.post("/auth/login", json=account)
        response.raise_for_status()
        return {"Authorization": f"Bearer {response.json()['access_token']}"}

    async def burst(self, method, path, count, **kwargs):
        async with httpx2.AsyncClient(base_url=self.base_url, timeout=12, trust_env=False) as client:
            return await asyncio.gather(*(client.request(method, path, **kwargs) for _ in range(count)))


def wait_for(check, timeout=40):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := check():
            return result
        time.sleep(0.4)
    raise AssertionError("Timed out waiting for the expected runtime state")


def counts(responses):
    return dict(Counter(response.status_code for response in responses))


def upstreams(responses):
    return sorted({response.headers["X-Dispatch-Upstream"] for response in responses})


def advance(runtime, order, headers, *states):
    for previous, current in zip(states, states[1:]):
        response = runtime.client.patch(
            f"/orders/{order}/status", headers=headers,
            json={"expected_status": previous, "status": current},
        )
        assert response.status_code == 200, (previous, current, response.status_code, response.text)


def verify_business(runtime, accounts):
    call = runtime.client
    sql = runtime.sql
    burst = lambda *args, **kwargs: asyncio.run(runtime.burst(*args, **kwargs))
    customer, restaurant, rider, admin = (runtime.login(accounts[role]) for role in (
        "customer", "restaurant", "rider", "admin",
    ))
    auth = [call.get("/admin/orders", headers=admin) for _ in range(8)]
    assert counts(auth) == {200: 8} and len(upstreams(auth)) == 2
    print("One admin JWT accepted on", upstreams(auth), flush=True)
    (restaurant_id,) = [row["id"] for row in call.get("/restaurants").json() if row["name"] == "Tamarind & Co."]
    menu = {row["name"]: row for row in call.get(f"/restaurants/{restaurant_id}/menu").json()}
    coconut = menu["Coconut rice bowl"]
    coffee = menu["Filter coffee"]
    rider_id = int(sql("SELECT id FROM delivery_partners WHERE name = 'Asha Rao';"))

    def payload(item, quantity=1):
        return {"restaurant_id": restaurant_id, "items": [{"menu_item_id": item["id"], "quantity": quantity}]}

    replay = burst("POST", "/orders", 8, json=payload(coconut, 2), headers={
        **customer, "Idempotency-Key": "runtime-idempotency",
    })
    assert counts(replay) == {201: 8} and len(upstreams(replay)) == 2
    assert all(response.json() == replay[0].json() for response in replay)
    order = int(replay[0].json()["id"])
    assert sql(f"SELECT count(*) FROM outbox_events WHERE order_id = {order};") == "1"
    assert int(sql(f"SELECT stock FROM menu_items WHERE id = {int(coconut['id'])};")) == coconut["stock"] - 2
    print("Idempotency:", counts(replay), "one order, one event, two units deducted", flush=True)

    coffee_id = int(coffee["id"])
    sql(f"UPDATE menu_items SET stock = 3 WHERE id = {coffee_id};")
    purchases = burst("POST", "/orders", 12, json=payload(coffee), headers=customer)
    assert counts(purchases) == {201: 3, 409: 9} and len(upstreams(purchases)) == 2
    assert sql(f"SELECT stock FROM menu_items WHERE id = {coffee_id};") == "0"
    orders = [int(response.json()["id"]) for response in purchases if response.status_code == 201]
    order_list = ", ".join(map(str, orders))
    print("Inventory:", counts(purchases), "stock 0", flush=True)

    try:
        runtime.compose("stop", "assignment-jobs")
        response = call.patch(
            f"/delivery-partners/{rider_id}/location", headers=rider,
            json={"latitude": 12.9756, "longitude": 77.5967},
        )
        response.raise_for_status()
        for order_id in orders:
            advance(runtime, order_id, restaurant, "PLACED", "ACCEPTED", "PREPARING", "READY")
        pending = f"SELECT count(*) FROM delivery_assignment_jobs WHERE order_id IN ({order_list}) AND state = 'PENDING';"
        wait_for(lambda: sql(pending) == "3")

        async def assignment_race():
            async with httpx2.AsyncClient(base_url=runtime.base_url, timeout=8, trust_env=False) as client:
                return await asyncio.gather(*(
                    client.post(f"/orders/{order_id}/assignment", headers=admin)
                    for order_id in orders * 2
                ))

        assignments = asyncio.run(assignment_race())
        assert counts(assignments) == {201: 1, 409: 5} and len(upstreams(assignments)) == 2
        active = f"SELECT order_id FROM delivery_assignments WHERE completed_at IS NULL AND order_id IN ({order_list});"
        assigned_order = int(sql(active))
        advance(runtime, assigned_order, rider, "READY", "OUT_FOR_DELIVERY", "DELIVERED")
    finally:
        runtime.compose("start", "assignment-jobs")
    wait_for(lambda: sql(f"""
        SELECT count(*) FROM delivery_assignments AS assignment
        JOIN delivery_assignment_jobs AS job ON job.order_id = assignment.order_id
        WHERE assignment.order_id IN ({order_list}) AND assignment.completed_at IS NULL
        AND job.state = 'COMPLETED';
    """) == "1")
    assert sql("SELECT count(*) FROM (SELECT partner_id FROM delivery_assignments WHERE completed_at IS NULL GROUP BY partner_id HAVING COUNT(*) > 1) AS duplicates;") == "0"
    print("Assignment race:", counts(assignments), "zero duplicate active partners. Pending job assigned after restart.", flush=True)

    try:
        runtime.compose("stop", "kafka")
        order_during_outage = call.post("/orders", json=payload(coconut), headers=customer)
        assert order_during_outage.status_code == 201
        outage_id = int(order_during_outage.json()["id"])
        assert sql(f"SELECT count(*) FROM outbox_events WHERE order_id = {outage_id} AND published_at IS NULL;") == "1"
    finally:
        runtime.compose("up", "-d", "--wait", "--wait-timeout", "90", "--no-deps", "kafka")
    wait_for(lambda: sql(f"SELECT count(*) FROM outbox_events WHERE order_id = {outage_id} AND published_at IS NOT NULL;") == "1")
    print("Kafka outage: committed HTTP 201 with 1 pending event, then published after recovery.", flush=True)

    try:
        runtime.compose("stop", "redis")
        reads = [call.get("/restaurants") for _ in range(4)]
        assert counts(reads) == {200: 4} and len(upstreams(reads)) == 2
        assert call.post("/orders", json=payload(coconut), headers=customer).status_code == 201
    finally:
        runtime.compose("up", "-d", "--wait", "--no-deps", "redis")
    print("Redis outage: both replicas served PostgreSQL reads and an authenticated order committed.", flush=True)

    wait_for(lambda: sql("SELECT count(*) FROM outbox_events WHERE published_at IS NULL;") == "0")
    before = sql("SELECT count(*), sum(total_price_paise) FROM orders;")
    offsets = runtime.offsets()
    runtime.compose("restart", "db", "kafka")
    runtime.compose("up", "-d", "--wait", "--wait-timeout", "90", "--no-deps", "db", "kafka")
    assert sql("SELECT count(*), sum(total_price_paise) FROM orders;") == before
    assert runtime.offsets() == offsets
    print("Persistence: order count and total", before, "and Kafka end offsets", offsets, "unchanged.", flush=True)


def verify_rate_limit(runtime):
    env = {
        **os.environ,
        "DISPATCH_CONTAINER_RATE_LIMIT_ENABLED": "true",
        "REDIS_RATE_LIMIT_CAPACITY": "4",
        "REDIS_RATE_LIMIT_REFILL_PER_SECOND": "0.01",
    }
    try:
        runtime.compose("up", "-d", "--wait", "--no-deps", "api", "api-2", env=env)
        # Wait for the proxy to see the replacement endpoints.
        wait_for(lambda: all(runtime.client.get("/health").status_code == 200 for _ in range(4)))

        async def requests():
            async with httpx2.AsyncClient(base_url=runtime.base_url, timeout=8, trust_env=False) as client:
                return await asyncio.gather(*(
                    client.get("/restaurants", headers={"X-Forwarded-For": f"198.51.100.{number}"})
                    for number in range(1, 13)
                ))

        responses = asyncio.run(requests())
        assert counts(responses) == {200: 4, 429: 8} and len(upstreams(responses)) == 2, counts(responses)
        assert all(response.headers.get("Retry-After") for response in responses if response.status_code == 429)
        print("Rate limiting across both replicas with spoofed forwarding headers:", counts(responses), flush=True)
    finally:
        runtime.compose("up", "-d", "--wait", "--no-deps", "api", "api-2")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--env-file", required=True, type=Path)
    parser.add_argument("--accounts", type=Path)
    parser.add_argument("--url", default="http://127.0.0.1:8080")
    parser.add_argument("--rate-only", action="store_true")
    args = parser.parse_args()
    if not args.project.startswith(("dispatch-benchmark-", "dispatch82")) or urlsplit(args.url).hostname != "127.0.0.1":
        parser.error("Use a disposable dispatch-benchmark-* project with a loopback URL")
    runtime = Runtime(args)
    with runtime.client:
        database = runtime.sql("SELECT current_database();")
        if database != "dispatch82" and not database.startswith("dispatch_demo"):
            parser.error("The Compose project must use a disposable dispatch82 or dispatch_demo database")
        if args.rate_only:
            verify_rate_limit(runtime)
        else:
            if not args.accounts:
                parser.error("--accounts is required for business probes")
            verify_business(runtime, json.loads(args.accounts.read_text(encoding="utf-8-sig")))


if __name__ == "__main__":
    main()
