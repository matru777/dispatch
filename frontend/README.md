# Dispatch frontend

React and TypeScript serve the customer, restaurant, rider, and admin workspaces. FastAPI enforces permissions and business rules.

## Start locally

Use Node.js 22.18 or newer. Start the API with the [host development guide](../docs/LOCAL_DEVELOPMENT.md#host-development). To exercise delivery, start the Kafka workers and enable tracking as described in [Order events and workers](../docs/LOCAL_DEVELOPMENT.md#order-events-and-workers).

```powershell
Set-Location frontend
npm ci
npm run dev
```

Open [Vite](http://127.0.0.1:5173). The proxy forwards `/api` and WebSockets to `http://127.0.0.1:8000` by default. Set `DISPATCH_API_URL` in `frontend/.env.local` to use another local API. The production build expects a same-origin proxy. Keep backend secrets in the backend environment.

## Tests and disposable browser demo

```powershell
npm run lint
npm run typecheck
npm test
npm run build
```

From `frontend/`, run `npm run test:e2e` with Chrome and the local PostgreSQL, Redis, and Kafka services running. Load the [PostgreSQL environment](../docs/LOCAL_DEVELOPMENT.md#local-postgresql) in the test shell. The default test fixture needs Vite port 5175, API port 8020, and an unused Redis logical database 10. It starts the API and assignment workers and cleans up its disposable resources.

To test the Nginx build instead, start a fresh [Docker project](../docs/LOCAL_DEVELOPMENT.md#docker-runtime) with `--profile balanced` and the disposable database. From the repository root, generate fresh accounts into an ignored file:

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

This mode checks that a GPS update handled by one replica reaches a WebSocket connected to the other. The screenshots from the container run go into the ignored Playwright output directory. Remove the generated account file after use, and clear the two `DISPATCH_E2E_*` variables before using the default fixture again.

## Screenshots

[Customer](docs/screenshots/customer.png) · [Restaurant](docs/screenshots/restaurant.png) · [Rider](docs/screenshots/rider.png) · [Admin](docs/screenshots/admin.png) · [Live tracking](docs/screenshots/tracking.png)

The map uses [OpenStreetMap tiles](https://operations.osmfoundation.org/policies/tiles/) with Leaflet attribution. The simulator sends synthetic points near the pickup.

Food photos are illustrative Unsplash images. [Thali](https://images.unsplash.com/photo-1546833999-b9f581a1996d) · [Dosa](https://images.unsplash.com/photo-1668236543090-82eba5ee5976) · [Curry](https://images.unsplash.com/photo-1603894584373-5ac82b2ae398) · [Biryani](https://images.unsplash.com/photo-1631515242808-497c3fbd3972) · [Samosas](https://images.unsplash.com/photo-1601050690597-df0568f70950)
