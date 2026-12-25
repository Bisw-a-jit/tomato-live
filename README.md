# Tomato Live

Order dispatch and live tracking backend: FastAPI, Postgres, Redis. Design notes: [ARCHITECTURE.md](ARCHITECTURE.md).
Interactive API docs (OpenAPI) at `/docs`.

## Run locally
    docker compose up --build        # API on http://localhost:8000

## Environment
| Name | Purpose |
|---|---|
| DATABASE_URL | Postgres connection string (direct, non-pooled) |
| JWT_SECRET | Long random string |
| WEBHOOK_SECRET | Payment webhook signing secret (`whsec_aiopen_r2_test` for the brief's tests) |
| ENABLE_EVAL_HOOKS | `true` enables `POST /api/eval/actors` |
| REDIS_URL | Optional. Defaults to the Redis bundled in the container |
| ANTHROPIC_API_KEY, ANTHROPIC_MODEL | Optional. Enables the Claude-powered support answers (default model `claude-haiku-5-5`) |
| ADMIN_EMAIL, ADMIN_PASSWORD | Optional. Creates an admin account at startup |
| OFFER_TTL_SECONDS, DISPATCH_RADIUS_KM, RIDER_OFFLINE_SECONDS, GIVE_UP_MINUTES | Optional. Defaults 30, 10, 60, 15 |

## API
All errors: `{"error": {"code", "message", "details"}}`. Auth: `Authorization: Bearer <jwt>`.
Roles: customer, restaurant, rider, admin (admins come from `ADMIN_EMAIL`/`ADMIN_PASSWORD`, or the eval hook).

| Endpoint | Who | Notes |
|---|---|---|
| POST /api/auth/register, /api/auth/login | anyone | rate limited |
| POST /api/orders | customer | `Idempotency-Key` header. Body: `restaurant_id` plus `items` (`name`, `quantity`, `price`) or `total`; optional `lat`, `lng` |
| GET /api/orders/{id} | customer, restaurant, rider, admin | only parties to the order |
| POST /api/orders/{id}/status | restaurant, rider, customer, admin | `{"status": "READY"}`; illegal moves are `409` |
| POST /api/payments/webhook | payment provider | signed, see ARCHITECTURE.md |
| POST /api/riders/{id}/location | rider | `{"lat", "lng"}` every 5 s |
| GET /api/riders/{id}/offers | rider | `{"offers": [{"offer_id", "order_id"}]}` |
| POST /api/riders/{id}/offers/{offerId}/accept | rider | `409 OFFER_EXPIRED` after 30 s |
| GET /api/orders/{id}/track | order parties | SSE, below |
| POST /api/support/ask | customer, admin | `{"question", "order_id"?}` |
| GET /api/admin/delays | admin | late orders with reasons |
| POST /api/eval/actors | test hook | only when `ENABLE_EVAL_HOOKS=true` |

## Realtime tracking (SSE)
`GET /api/orders/{id}/track` streams Server-Sent Events. Send `Authorization: Bearer <jwt>`, or `?token=<jwt>` for
browsers (`EventSource` cannot set headers). Every message carries the full state:

    event: snapshot            (first message)    event: update   (every change after that)
    data: {"order_id": "...", "status": "READY",
           "rider": {"id": "...", "lat": 17.41, "lng": 78.48} | null,
           "eta_seconds": 540, "eta_minutes": 9, "updated_at": 1766500000.1}

Updates fire on every status change, on rider assignment, and on each rider location ping. The stream closes after
DELIVERED or CANCELLED. ETA = rider to restaurant + 2 min handover + restaurant to customer (rider to customer once
picked up), at 22 km/h with a 1.35 road factor.

## Tests (run against any running server)
    python tests/day2_check.py  URL     # orders, idempotency, state machine, webhook
    python tests/day3_check.py  URL 30  # dispatch races (30 = offer timeout in seconds)
    python tests/day4_check.py  URL     # live tracking and ETA
    python tests/day5_check.py  URL     # AI support, ops delays, rate limit
    python tests/test_classify.py       # delay classifier (no server needed)
    python scripts/simulate.py URL --orders 200 --riders 100 --duration 120   # load simulator

## Bonus
Rate limiting (login, register, support). Not built: order batching, surge-aware assignment.
