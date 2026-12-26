# Tomato Live

Order dispatch and live tracking backend: FastAPI, Postgres, Redis. Design notes: [ARCHITECTURE.md](ARCHITECTURE.md).
Interactive API docs (OpenAPI) at `/docs`.

## Setup
Live deployment: https://tomato-live-gtg4.onrender.com (docs at `/docs`, health at `/health`).

**With Docker** (Postgres, Redis and the API):

    docker compose up --build        # API on http://localhost:8000

**Without Docker:** needs Python 3.12, a Postgres database and Redis.

    pip install -r requirements.txt
    cp .env.example .env             # fill in DATABASE_URL, JWT_SECRET, WEBHOOK_SECRET (export them in your shell)
    uvicorn app.main:app --port 8000

Tables are created automatically at startup. All variables are listed in `.env.example` and below.

## Test logins
There are no built-in passwords. Create accounts yourself:

- **Register:** `POST /api/auth/register` with `{"email": "a@b.com", "password": "password123", "role": "customer"}`
  (roles: `customer`, `restaurant`, `rider`). `POST /api/auth/login` returns a token.
- **Ready-made actors with tokens** (needs `ENABLE_EVAL_HOOKS=true`, which the live deployment has):
  `POST /api/eval/actors` with `{"riders": 2, "restaurants": 1, "customers": 1, "admins": 1, "near": {"lat": 17.4, "lng": 78.48}}`.
- **Admin:** cannot self-register. Use `"admins": 1` in the call above, or set `ADMIN_EMAIL` and `ADMIN_PASSWORD`.
- In `/docs`, click **Authorize** and paste a token to try the endpoints.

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

## Feature status
| Item | Status |
|---|---|
| M1 Auth, roles, validation, one error format | Done (JWT, 4 roles, `{"error": {...}}` everywhere, shown in `/docs`) |
| M2 State machine, idempotent order creation | Done, tested (`tests/day2_check.py`) |
| M3 Rider locations in Redis GEO, offline after 60 s | Done, tested |
| M4 Dispatch: nearest rider, 30 s offers, race-safe | Done, tested with parallel accepts and a 20-order stampede (`tests/day3_check.py`) |
| M5 Live tracking (SSE) with ETA | Done, tested (`tests/day4_check.py`) |
| M6 Payment webhook: signature, replay, idempotency | Done, tested |
| M7 AI support through tool calls + delay classification | Done. Tools: `get_order_details`, `list_my_orders`. Without `ANTHROPIC_API_KEY` (the live deployment's current setting) answers come from the same tools via a rule-based path. Delay classifier and `GET /api/admin/delays` for ops |
| G1 Integration tests for dispatch races | Done (black-box scripts against a running server, no pytest) |
| G2 Simulator (200+ orders, 100 moving riders) | Done (`scripts/simulate.py`). Zero double assignments in every run, including 300 orders / 100 riders on a 0.1 CPU free instance |
| Bonus: rate limiting | Done for login, register and support |
| Bonus: order batching, surge-aware assignment | Not built |

Known limits: API and workers share one process; Redis runs inside the container, so a restart clears rider
locations until the next ping (5 s) and dispatch recovers from Postgres. On a small free instance, 300 orders in 2
minutes slows dispatch (95th percentile about 16 s in my last run) although correctness holds.

## AI usage log
I used **Claude (Anthropic)** as a pair-programming assistant throughout this project, in a chat conversation. What it did:
- Proposed the architecture (Postgres as source of truth, Redis for locations and the queue, SSE for tracking) and wrote
  the first version of the code, tests, simulator, Dockerfile and docs, which I then ran.
- Helped diagnose failures from my test output (for example a stale-order interference bug, a webhook event-id
  collision, and a connection-drop problem on the free instance) and wrote the fixes.

What I did myself: created the GitHub repo, Neon database and Render deployment, ran every test against the live site,
changed the secrets, read the code and architecture notes to prepare for the walkthrough, and decided what to submit.

AI inside the product: the support endpoint can call Claude (`claude-haiku-5-5`) with two lookup tools; its answer is
rejected in favour of a rule-based one if it skips the tools, contradicts the data, or the API fails.

