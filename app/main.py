import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import auth, config, db, errors, dispatch, eval_hooks, orders, payments, riders, support, tracking


@asynccontextmanager
async def lifespan(_):
    await db.connect()
    await auth.seed_admin()
    tasks = dispatch.start() if config.RUN_DISPATCH_WORKER else []
    yield
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await db.close()


app = FastAPI(title="Tomato Live", lifespan=lifespan, responses=errors.DOC_RESPONSES,
              description="Order dispatch and live tracking. Errors always look like "
                          "{\"error\": {\"code\", \"message\", \"details\"}}. Live tracking is SSE: "
                          "GET /api/orders/{id}/track (see README).")
errors.install(app)
app.include_router(auth.router)
app.include_router(orders.router)
app.include_router(payments.router)
app.include_router(riders.router)
app.include_router(tracking.router)
app.include_router(support.router)
if config.ENABLE_EVAL_HOOKS:
    app.include_router(eval_hooks.router)


@app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
async def root():
    """Landing response, so opening the bare link shows the service is up and where to look."""
    return {"service": "Tomato Live", "status": "running", "docs": "/docs", "health": "/health",
            "tracking": "GET /api/orders/{id}/track (SSE)"}


@app.api_route("/health", methods=["GET", "HEAD"])
async def health():
    await db.pool.fetchval("SELECT 1")
    await db.redis.ping()
    return {"ok": True}
