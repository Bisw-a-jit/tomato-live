from pathlib import Path

import asyncpg
from redis.asyncio import Redis

from app import config

pool: asyncpg.Pool | None = None
redis: Redis | None = None


async def connect():
    global pool, redis
    pool = await asyncpg.create_pool(config.DATABASE_URL, min_size=1, max_size=12)
    redis = Redis.from_url(config.REDIS_URL, decode_responses=True)
    schema = (Path(__file__).parent / "schema.sql").read_text()
    async with pool.acquire() as con, con.transaction():
        await con.execute("SELECT pg_advisory_xact_lock(1)")  # one instance migrates at a time
        await con.execute(schema)


async def close():
    await pool.close()
    await redis.aclose()
