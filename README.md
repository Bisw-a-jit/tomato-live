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
| ENABLE_EVAL_HOOKS | `true` enables `/api/eval/actors` |

## Status
Done: auth and roles, schema, error format, eval actor hook.
Next: orders, payments, locations, dispatch, tracking, AI support.
