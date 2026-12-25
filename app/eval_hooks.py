"""Test-only actor factory. Mounted only when ENABLE_EVAL_HOOKS=true."""
from fastapi import APIRouter
from pydantic import BaseModel, Field

import time

from app import db
from app.dispatch import GEO, SEEDED, SEEN
from app.auth import make_token

router = APIRouter(prefix="/api/eval", tags=["eval"])


class Point(BaseModel):
    lat: float = Field(ge=-85, le=85)  # Redis GEO latitude limit is about 85
    lng: float = Field(ge=-180, le=180)


class Actors(BaseModel):
    riders: int = Field(0, ge=0, le=500)
    restaurants: int = Field(0, ge=0, le=500)
    customers: int = Field(0, ge=0, le=500)
    admins: int = Field(0, ge=0, le=10)
    near: Point
    rider_capacity: int = Field(2, ge=1, le=10)


@router.post("/actors")
async def create_actors(body: Actors):
    out = {}
    wanted = [("riders", "rider", body.riders), ("restaurants", "restaurant", body.restaurants),
              ("customers", "customer", body.customers),
              ("admins", "admin", body.admins)]
    async with db.pool.acquire() as con, con.transaction():
        for key, role, count in wanted:
            capacity = body.rider_capacity if role == "rider" else 0
            rows = await con.fetch(
                "INSERT INTO users (role, lat, lng, capacity) "
                "SELECT $1, $2, $3, $4 FROM generate_series(1, $5::int) RETURNING id",
                role, body.near.lat, body.near.lng, capacity, count)
            if key == "admins" and not count:
                continue  # only returned when asked for
            out[key] = [{"id": str(r["id"]), "token": make_token(r["id"], role),
                         **({"capacity": capacity} if role == "rider" else {})} for r in rows]
    if out.get("riders"):  # riders start online at `near`, until their own pings say otherwise
        async with db.redis.pipeline(transaction=False) as p:
            for r in out["riders"]:
                p.geoadd(GEO, (body.near.lng, body.near.lat, r["id"]))
                p.zadd(SEEN, {r["id"]: time.time()})
                p.sadd(SEEDED, r["id"])
            await p.execute()
    return out
