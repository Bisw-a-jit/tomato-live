# Tomato Live

Order dispatch and live tracking backend (FastAPI, Postgres, Redis).

## Run locally
    docker compose up --build

API docs: http://localhost:8000/docs

## Environment
| Name | Purpose |
|---|---|
| DATABASE_URL | Postgres connection string |
| REDIS_URL | Redis connection string |
| JWT_SECRET | Long random string (32+ characters) |
| WEBHOOK_SECRET | Payment webhook signing secret (`whsec_aiopen_r2_test` for the brief's tests) |
| ENABLE_EVAL_HOOKS | `true` enables `/api/eval/actors` |

## Realtime tracking (SSE)
`GET /api/orders/{id}/track` streams Server-Sent Events. Send `Authorization: Bearer <jwt>`, or
`?token=<jwt>` for browsers (`EventSource` cannot set headers). Only the order's customer, restaurant,
assigned rider and admins may subscribe.

Every message carries the full state:

    event: snapshot            (first message)    event: update   (every change after that)
    data: {"order_id": "...", "status": "READY",
           "rider": {"id": "...", "lat": 17.41, "lng": 78.48} | null,
           "eta_seconds": 540, "eta_minutes": 9, "updated_at": 1766500000.1}

Updates fire on every status change, when a rider is assigned, and on each rider location ping. The stream
closes after DELIVERED or CANCELLED. ETA = rider -> restaurant + 2 min handover + restaurant -> customer
(or rider -> customer once picked up), at 22 km/h with a 1.35 road factor.

## Simulator
    python scripts/simulate.py https://YOUR-APP --orders 200 --riders 100 --duration 120

## Status
Done: auth and roles, schema, error format, eval hook, orders, state machine, idempotency, payment webhook.
Done (day 3): rider locations (Redis GEO), queue-driven dispatch worker, offers with 30s timeout, accept endpoint, race tests.
Done (day 4): live tracking over SSE with ETA, load simulator.
Next: AI support, ARCHITECTURE.md, final cleanup.
