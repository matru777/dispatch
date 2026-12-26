# Checkpoint 5.4 tracking verification

Run from the repository root with the PostgreSQL environment loaded, Redis available, and the current requirements installed.

```powershell
.\.venv\Scripts\python.exe -m experiments.verify_delivery_tracking experiments/results/checkpoint_5.4/latency.json
```

The experiment created a disposable PostgreSQL database and one synthetic order and courier. It started two separate Uvicorn processes with loopback listeners. Both processes hosted one WebSocket subscriber, and all updates were written through HTTP to the first process. The second process used Redis to learn that it should refresh its PostgreSQL snapshot. A 30-second idle refresh and a three-second receive deadline kept successful timed updates separate from periodic refreshes.

One client drove 10 warm-ups followed by 50 sequential updates. Each sample starts before dispatching the HTTP PATCH and ends when the WebSocket client on the second process receives and decodes the update. The metric includes local HTTP transport, the database write, Redis notification, the database reread and WebSocket transport. p95 is nearest rank.

| Measurements | Median (ms) | p95 (ms) |
| ---: | ---: | ---: |
| 50 | 15.2272 | 17.1755 |

Both subscribers received the same location versions. A third process configured with an unreachable Redis endpoint accepted a location write and delivered it on its next database refresh. Both original sockets received the terminal message on delivery and closed. The order channel had zero subscribers afterward. The experiment removed the disposable database and the courier's Redis GEO and version entries.

These timings describe a single local run with two subscribers, a single courier, and warm connections. [Raw samples](latency.json)
