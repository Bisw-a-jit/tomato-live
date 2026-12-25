import time
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app import db, events
from app.auth import require
from app.dispatch import GEO, SEEDED, SEEN
from app.errors import AppError
from app.orders import order_json

router = APIRouter(prefix="/api/riders", tags=["riders"])
rider_or_admin = require("rider", "admin")


def only_self(user: dict, rider_id: UUID) -> None:
    if user["role"] == "rider" and user["sub"] != str(rider_id):
        raise AppError(403, "FORBIDDEN", "You can only act as yourself")


class Ping(BaseModel):
    lat: float = Field(ge=-85, le=85)  # Redis GEO cannot store latitudes beyond about 85
    lng: float = Field(ge=-180, le=180)


@router.post("/{rider_id}/location")
async def ping_location(rider_id: UUID, body: Ping, user: dict = Depends(rider_or_admin)):
    only_self(user, rider_id)
    # Two O(log n) Redis writes, no database. Position in a GEO set, last-seen time in a sorted set.
    async with db.redis.pipeline(transaction=False) as p:
        p.geoadd(GEO, (body.lng, body.lat, str(rider_id)))
        p.zadd(SEEN, {str(rider_id): time.time()})
        p.smembers(f"rider:orders:{rider_id}")  # the orders this rider is carrying (kept in Redis too)
        p.srem(SEEDED, str(rider_id))  # a real ping: this rider is no longer a placeholder
        carrying = (await p.execute())[2]
    for order_id in carrying:  # tell each customer's live stream, still without touching Postgres
        await events.publish(order_id, "location", lat=body.lat, lng=body.lng)
    return {"ok": True}


@router.get("/{rider_id}/offers")
async def list_offers(rider_id: UUID, user: dict = Depends(rider_or_admin)):
    only_self(user, rider_id)
    rows = await db.pool.fetch(
        "SELECT id, order_id, expires_at FROM offers "
        "WHERE rider_id = $1 AND status = 'pending' AND expires_at > now() ORDER BY expires_at", rider_id)
    return {"offers": [{"offer_id": str(r["id"]), "order_id": str(r["order_id"]),
                        "expires_at": r["expires_at"].isoformat()} for r in rows]}


@router.post("/{rider_id}/offers/{offer_id}/accept")
async def accept_offer(rider_id: UUID, offer_id: UUID, user: dict = Depends(rider_or_admin)):
    only_self(user, rider_id)
    outcome, order = None, None
    # Lock order: order row, then offer row, then rider row. Everything that touches these
    # rows takes them in this same order, so two requests can wait on each other but never deadlock.
    async with db.pool.acquire() as con, con.transaction():
        order_id = await con.fetchval("SELECT order_id FROM offers WHERE id = $1 AND rider_id = $2",
                                      offer_id, rider_id)
        if order_id is None:
            raise AppError(404, "OFFER_NOT_FOUND", "No such offer for this rider")
        order = await con.fetchrow("SELECT * FROM orders WHERE id = $1 FOR UPDATE", order_id)
        offer = await con.fetchrow(
            "SELECT status, expires_at <= now() AS late FROM offers WHERE id = $1 FOR UPDATE", offer_id)

        if offer["status"] == "accepted":
            outcome = "ok"  # same rider asking twice: answer the same, change nothing
        elif offer["status"] == "expired":  # the sweeper got there first: still "too late" to the rider
            outcome = "expired"
        elif offer["status"] != "pending":
            outcome = "not_pending"
        elif offer["late"]:  # accepted after the 30 seconds: too late, the order moves on
            await con.execute("UPDATE offers SET status = 'expired' WHERE id = $1", offer_id)
            outcome = "expired"
        elif order["status"] != "READY" or order["rider_id"] is not None:
            await con.execute("UPDATE offers SET status = 'cancelled' WHERE id = $1", offer_id)
            outcome = "unavailable"
        elif not await con.fetchval(  # one atomic statement: the capacity test and the increment together
                "UPDATE users SET active_orders = active_orders + 1 "
                "WHERE id = $1 AND active_orders < capacity RETURNING 1", rider_id):
            await con.execute("UPDATE offers SET status = 'cancelled' WHERE id = $1", offer_id)
            outcome = "full"
        else:
            order = await con.fetchrow(
                "UPDATE orders SET rider_id = $2, updated_at = now() WHERE id = $1 RETURNING *",
                order_id, rider_id)
            await con.execute("UPDATE offers SET status = 'accepted' WHERE id = $1", offer_id)
            await con.execute("INSERT INTO order_events (order_id, kind) VALUES ($1, 'RIDER_ASSIGNED')", order_id)
            outcome = "ok"

    errors = {
        "expired": (409, "OFFER_EXPIRED", "The 30 seconds ran out; this order was offered to another rider"),
        "not_pending": (409, "OFFER_NOT_PENDING", "This offer is no longer open"),
        "unavailable": (409, "ORDER_UNAVAILABLE", "This order is no longer available"),
        "full": (409, "RIDER_AT_CAPACITY", "You are already carrying as many orders as you can"),
    }
    if outcome in errors:
        raise AppError(*errors[outcome])
    await db.redis.sadd(f"rider:orders:{rider_id}", str(order_id))
    await events.publish(order_id, "assigned")
    return {"offer_id": str(offer_id), "order_id": str(order_id), "status": "accepted",
            "order": order_json(order)}
