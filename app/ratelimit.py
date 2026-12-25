from fastapi import Request

from app import db
from app.errors import AppError


async def hit(key: str, limit: int, window: int = 60) -> None:
    """Fixed-window counter in Redis: at most `limit` calls per `window` seconds per key."""
    redis_key = f"rl:{key}"
    count = await db.redis.incr(redis_key)
    if count == 1:
        await db.redis.expire(redis_key, window)
    if count > limit:
        raise AppError(429, "RATE_LIMITED", f"Too many requests, try again in about {window} seconds")


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")  # behind Render's proxy the real IP is first here
    return forwarded.split(",")[0].strip() if forwarded else (request.client.host if request.client else "unknown")
