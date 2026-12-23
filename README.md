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

## Status
Done: auth and roles, schema, error format, eval hook, orders, state machine, idempotency, payment webhook.
Done (day 3): rider locations (Redis GEO), queue-driven dispatch worker, offers with 30s timeout, accept endpoint, race tests.
Next: live tracking + ETA, AI support, simulator.
