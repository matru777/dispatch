# Dispatch frontend

One React and TypeScript application serves four role-specific workspaces. The FastAPI application remains the source of truth for ownership, inventory, checkout, order transitions and assignment.

## Start locally

1. Use Node.js 22.18 or newer. From the repository root, [load the PostgreSQL settings and apply the schema](../docs/LOCAL_DEVELOPMENT.md#local-postgresql), then [set the API signing secret](../docs/LOCAL_DEVELOPMENT.md#authentication-and-local-provisioning).
2. Start the local services with `docker compose --profile kafka up -d --wait db redis kafka`. For automatic assignment, ensure the [order event and DLQ topics](../docs/LOCAL_DEVELOPMENT.md#order-events-and-workers) exist.
3. In the API shell, enable events and tracking and bind Uvicorn to loopback.

```powershell
$env:DISPATCH_ENV = 'local'
$env:DELIVERY_TRACKING_ENABLED = 'true'
$env:KAFKA_ORDER_EVENTS_ENABLED = 'true'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --loop asyncio:SelectorEventLoop --ws websockets-sansio --no-proxy-headers
```

4. In separate shells with the same PostgreSQL and Redis settings, start the workers.

```powershell
.\.venv\Scripts\python.exe -m app.workers.outbox_relay
.\.venv\Scripts\python.exe -m app.workers.order_event_worker delivery-assignment
.\.venv\Scripts\python.exe -m app.workers.delivery_assignment_worker
```

5. Start Vite and visit [http://127.0.0.1:5173](http://127.0.0.1:5173).

```powershell
Set-Location frontend
npm ci
npm run dev
```

The development proxy forwards `/api` to `http://127.0.0.1:8000`. Set `DISPATCH_API_URL` in `frontend/.env.local` to point at a different local API. Vite preserves the host and WebSocket origin and adjusts the tracking cookie path to include `/api`. Keep backend secrets in the backend environment. The static output of `npm run build` is in `dist/` and expects a same-origin API arrangement. This checkpoint uses the local Vite proxy.

## Role demo

Use a dedicated local database for manual demos. Register a customer from the UI. Use the existing [provisioning command](../docs/LOCAL_DEVELOPMENT.md#authentication-and-local-provisioning) to create an admin, link a restaurant login to a seeded restaurant, and link a rider login to a partner record created by the admin UI. Keep the roles in separate browser profiles or isolated browser contexts. The frontend keeps access tokens in per-tab session storage for the demo.

For synthetic pickup coordinates, run this against the demo database and substitute the restaurant ID your account owns:

```sql
UPDATE restaurants SET latitude = 12.9752, longitude = 77.5963 WHERE id = 1;
```

Set the rider available and provide a fresh nearby location through the existing authenticated `PATCH /delivery-partners/{partner_id}/location` endpoint. For this example use `{"latitude":12.9756,"longitude":77.5967}`. The automated demo below supplies the initial order-independent location and GEO entry automatically. Once assigned, the rider UI can send simulated points itself.

1. The customer adds a dish, opens the cart, and places an order with simulated payment approval.
2. The restaurant accepts, starts preparing, and marks the order ready.
3. The outbox relay publishes the event. Kafka creates the assignment job, and the worker selects the nearby rider. The restaurant and admin views show the assignment.
4. The rider confirms pickup and starts GPS simulation. The customer sees the location updates on the order’s map. The rider can stop the simulator at any time.
5. The rider completes delivery. The order timeline ends at Delivered, live tracking closes, and the rider becomes available again.

The map uses [OpenStreetMap tiles](https://operations.osmfoundation.org/policies/tiles/) with Leaflet attribution. Tile access requires an internet connection. The demo simulator follows a short synthetic path near the restaurant. It does not create a customer address or compute road directions.

## Tests and disposable browser demo

From the repository root, load the PostgreSQL settings from the [local PostgreSQL section](../docs/LOCAL_DEVELOPMENT.md#local-postgresql), install the optional Kafka dependencies with `.\.venv\Scripts\python.exe -m pip install -r requirements-kafka.txt`, and start the local services. Use an installed Chrome browser and keep ports 5175 and 8020 and Redis logical database 10 available.

```powershell
Set-Location frontend
npm ci
npm run typecheck
npm run lint
npm test
npm run build
npm run test:e2e
```

The browser test starts a real Vite server, a disposable FastAPI instance, temporary Kafka resources and the assignment workers. It generates role-linked accounts and runs the complete demo through five isolated browser contexts, including a second customer to verify ownership. The fixture removes its account credentials, database, Kafka resources and Redis keys.

To verify the built app, start a fresh [container project](../README.md#containerized-dispatch) with the balanced profile and a disposable database. From the repository root, pipe the fixture script into the API container and redirect its credentials to an ignored file. Run this once for the disposable database.

```powershell
New-Item -ItemType Directory -Force frontend/.demo | Out-Null
Get-Content frontend/e2e/demo_data.py -Raw |
    docker compose @runtime exec -T -e DISPATCH_DEMO_DB=dispatch_demo api python - |
    Set-Content frontend/.demo/container-accounts.json -Encoding ascii
Set-Location frontend
$env:DISPATCH_E2E_BASE_URL = 'http://127.0.0.1:8080'
$env:DISPATCH_E2E_ACCOUNTS = '.demo/container-accounts.json'
npm run test:e2e
```

This mode uses the running Nginx stack. It verifies that a location write handled on another replica reaches the customer's WebSocket. Screenshots from this run go to the ignored Playwright output directory. Remove the account file after the exercise. Clear the two `DISPATCH_E2E_*` variables before running the Vite-backed fixture again.

### Browser screenshots

[Customer](docs/screenshots/customer.png) · [Restaurant](docs/screenshots/restaurant.png) · [Delivery partner](docs/screenshots/rider.png) · [Admin](docs/screenshots/admin.png) · [Live tracking](docs/screenshots/tracking.png)

## Source layout

| Path | Responsibility |
| --- | --- |
| `src/main.tsx`, `src/session.tsx` | Navigation, role layouts and login sessions |
| `src/api.ts`, `src/types.ts` | Typed requests, server errors and stable checkout retry keys |
| `src/customer.tsx` | Restaurants, menu, cart and order history |
| `src/workspaces.tsx` | Restaurant, rider and admin views |
| `src/tracking.tsx` | Leaflet map and order-scoped WebSocket stream |
| `src/ui.tsx`, `src/style.css` | Shared UI and Tailwind styling |
| `e2e/` | Disposable backend fixture and browser verification |

Food photos are illustrative Unsplash images. [Thali](https://images.unsplash.com/photo-1546833999-b9f581a1996d) · [Dosa](https://images.unsplash.com/photo-1668236543090-82eba5ee5976) · [Curry](https://images.unsplash.com/photo-1603894584373-5ac82b2ae398) · [Biryani](https://images.unsplash.com/photo-1631515242808-497c3fbd3972) · [Samosas](https://images.unsplash.com/photo-1601050690597-df0568f70950)
