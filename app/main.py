import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import auth, config, db, errors, dispatch, eval_hooks, orders, payments, riders, tracking


@asynccontextmanager
async def lifespan(_):
    await db.connect()
    tasks = dispatch.start() if config.RUN_DISPATCH_WORKER else []
    yield
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await db.close()


app = FastAPI(title="Tomato Live", lifespan=lifespan)
errors.install(app)
app.include_router(auth.router)
app.include_router(orders.router)
app.include_router(payments.router)
app.include_router(riders.router)
app.include_router(tracking.router)
if config.ENABLE_EVAL_HOOKS:
    app.include_router(eval_hooks.router)


@app.get("/health")
async def health():
    await db.pool.fetchval("SELECT 1")
    await db.redis.ping()
    return {"ok": True}
