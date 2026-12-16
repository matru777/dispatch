# Dispatch codebase guide

Start with [`app/main.py`](../app/main.py). `lifespan()` waits for PostgreSQL, probes optional Redis, and closes both pools on shutdown. The file also defines `/health`, shared exception handlers, and router registration. Then choose a route in `app/api/` and trace its call into `app/services/`. Payload and response models live in `app/schemas/`. [`database/schema.sql`](../database/schema.sql) shows the constraints that back the services. Tests use the local PostgreSQL and Redis instances, and only `tests/test_restaurants.py` needs a separately running Uvicorn server.

## Restaurant browsing

1. [`app/api/restaurants.py`](../app/api/restaurants.py) handles the three reads in `list_restaurants()`, `get_restaurant()`, and `get_menu()`. Each passes a namespaced key, a Pydantic adapter, and a loader to `get_or_load()`.
2. On a cache miss that needs a database read, the loader calls the matching function in [`app/services/restaurants.py`](../app/services/restaurants.py). The service borrows a pooled connection and returns rows in ascending ID order. The menu query uses a left join to distinguish a missing restaurant from an empty menu.
3. The route maps `None` to `404` on detail and menu reads. FastAPI serializes successful data using the models in [`app/schemas/restaurants.py`](../app/schemas/restaurants.py).

## Cart modification

1. [`app/api/carts.py`](../app/api/carts.py) handles `get_cart()`, `add_cart_item()`, `update_cart_item()`, and `remove_cart_item()`. [`app/schemas/carts.py`](../app/schemas/carts.py) and [`app/schemas/orders.py`](../app/schemas/orders.py) validate payloads and responses.
2. [`app/services/carts.py`](../app/services/carts.py) takes the write through `add_item()`, `update_quantity()`, or `remove_item()`. Each calls `lock_cart()` to ensure a persistent customer cart row exists and acquire its `FOR UPDATE` lock. The add path enforces one restaurant per cart, and removal clears the restaurant when the cart becomes empty.
3. `read_cart()` calculates the cart total from live menu prices. The write and its resulting cart read share one transaction. `get_cart()` calls `read_cart()` directly. Inventory is deducted during order creation.

## Checkout

1. [`app/api/carts.py`](../app/api/carts.py) calls `checkout()` in [`app/services/carts.py`](../app/services/carts.py). It locks the cart through `lock_cart()`, then calls `read_cart()` to see the contents after any earlier edit or checkout.
2. For a simulated success, `checkout()` calls `insert_order()` in [`app/services/orders.py`](../app/services/orders.py) using the same cursor. After inventory deductions, order items, and initial history are written, `checkout()` inserts the payment and clears the cart. The service exits the connection context and commits before returning to the route.
3. The route calls `invalidate_menu()` in [`app/core/cache.py`](../app/core/cache.py) after a purchase. A simulated decline records the declined payment, preserves cart contents, and returns `402`. An exception rolls back the transaction.

## Direct order placement

1. [`app/api/orders.py`](../app/api/orders.py) validates the request through `OrderCreate` in [`app/schemas/orders.py`](../app/schemas/orders.py). Its `place_order()` handler calls `place_order()` in [`app/services/orders.py`](../app/services/orders.py).
2. The service borrows a connection and calls `insert_order()`. It validates the customer and restaurant, then calls `deduct_menu_item()` in ascending menu-item ID order. Each conditional update checks availability and stock and returns the unit price to save on the order item.
3. `insert_order()` records the order, items, and initial `PLACED` event. All writes commit together, or roll back together on error. The route invalidates the affected menu via `invalidate_menu()` after commit.

## Cancellation

1. [`app/api/orders.py`](../app/api/orders.py) handles `update_order_status()` and calls `transition_order()` in [`app/services/orders.py`](../app/services/orders.py).
2. `transition_order()` checks the state machine and applies a conditional update against the expected status. The winning cancellation calls `restore_inventory()` in ascending menu-item ID order, inserts a refund if a payment exists, and appends the cancellation history event in the same transaction.
3. After commit, `update_order_status()` calls `invalidate_menu()`. `get_order_history()` in the same route and service modules returns the stored events in recording order.

## Redis cache population

1. [`app/core/cache.py`](../app/core/cache.py) starts in `get_or_load()` and calls `read_cached()`. A valid cached result or confirmed-absence marker can satisfy the route immediately.
2. On a miss, `get_or_load()` acquires a per-key expiring lease with `SET NX PX`. Waiters poll Redis and can fall back to PostgreSQL if the wait budget expires or Redis fails. The owner calls `read_cached()` again before invoking the PostgreSQL loader supplied by the route.
3. `get_or_load()` validates and serializes the result, then writes it with an atomic TTL. Positive entries use jitter and confirmed absences use a fixed TTL. `release_lock()` uses `DELEX … IFEQ` to release only the matching lease. A loader error propagates and the lease is released in `finally`.

The README covers [local setup](../README.md#local-postgresql), [tests](../README.md#integration-tests), and [benchmarks](../README.md#benchmark). For past observations, see [project progress](PROGRESS.md) and the [recorded experiments](../experiments/results/).
