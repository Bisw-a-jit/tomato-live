from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import auth, config, db, errors, eval_hooks


@asynccontextmanager
async def lifespan(_):
    await db.connect()
    yield
    await db.close()


app = FastAPI(title="Tomato Live", lifespan=lifespan)
errors.install(app)
app.include_router(auth.router)
if config.ENABLE_EVAL_HOOKS:
    app.include_router(eval_hooks.router)


@app.get("/health")
async def health():
    await db.pool.fetchval("SELECT 1")
    await db.redis.ping()
    return {"ok": True}
