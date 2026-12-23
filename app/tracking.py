"""Live tracking over Server-Sent Events: GET /api/orders/{id}/track"""
import asyncio
import json
import math
import time
from uuid import UUID

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from app import db
from app.auth import decode_token
from app.dispatch import GEO
from app.errors import AppError
from app.orders import is_party

router = APIRouter(prefix="/api/orders", tags=["tracking"])
TERMINAL = {"DELIVERED", "CANCELLED"}
SPEED_KMH = 22.0          # a scooter in city traffic
ROAD_FACTOR = 1.35        # roads are longer than straight lines
HANDOVER_SECONDS = 120    # waiting for / collecting the food at the restaurant
NO_RIDER_SECONDS = 480    # typical wait for a rider when none is assigned yet


def km_between(a: tuple, b: tuple) -> float:
    """Straight-line distance (haversine) between two (lat, lng) points."""
    (la1, lo1), (la2, lo2) = a, b
    p1, p2 = math.radians(la1), math.radians(la2)
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lo2 - lo1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def travel_seconds(km: float) -> float:
    return km * ROAD_FACTOR / SPEED_KMH * 3600


def eta_seconds(st: dict) -> int | None:
    """Seconds until delivery, from where the rider is *now*."""
    status = st["status"]
    if status == "DELIVERED":
        return 0
    if status == "CANCELLED":
        return None
    restaurant, dest, pos = st["restaurant"], st["dest"], st["pos"]
    if status == "PICKED_UP":
        secs = travel_seconds(km_between(pos or restaurant, dest))
    elif st["rider_id"] and pos:  # rider is on the way to the restaurant
        secs = travel_seconds(km_between(pos, restaurant)) + HANDOVER_SECONDS \
               + travel_seconds(km_between(restaurant, dest))
    else:                         # nobody assigned yet: a rough guess
        secs = NO_RIDER_SECONDS + HANDOVER_SECONDS + travel_seconds(km_between(restaurant, dest))
    return int(round(secs))


def view(order_id, st: dict) -> dict:
    eta = eta_seconds(st)
    rider = None
    if st["rider_id"]:
        lat, lng = st["pos"] if st["pos"] else (None, None)
        rider = {"id": str(st["rider_id"]), "lat": lat, "lng": lng}
    return {"order_id": str(order_id), "status": st["status"], "rider": rider,
            "eta_seconds": eta, "eta_minutes": None if eta is None else math.ceil(eta / 60),
            "updated_at": time.time()}


async def load_state(order_id) -> dict:
    o = await db.pool.fetchrow(
        "SELECT o.status, o.rider_id, o.lat, o.lng, r.lat AS rlat, r.lng AS rlng "
        "FROM orders o JOIN users r ON r.id = o.restaurant_id WHERE o.id = $1", order_id)
    pos = None
    if o["rider_id"]:
        found = await db.redis.geopos(GEO, str(o["rider_id"]))
        if found and found[0]:
            pos = (found[0][1], found[0][0])  # Redis returns (lng, lat)
    return {"status": o["status"], "rider_id": o["rider_id"], "dest": (o["lat"], o["lng"]),
            "restaurant": (o["rlat"], o["rlng"]), "pos": pos}


def sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


async def stream(order_id: UUID):
    pubsub = db.redis.pubsub()
    await pubsub.subscribe(f"track:{order_id}")  # subscribe first, so nothing is missed between snapshot and updates
    try:
        state = await load_state(order_id)
        yield sse("snapshot", view(order_id, state))
        last_sent = time.time()
        while state["status"] not in TERMINAL:
            msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            if msg is None:
                if time.time() - last_sent > 15:  # keep proxies from closing an idle connection
                    yield ": keepalive\n\n"
                    last_sent = time.time()
                continue
            event = json.loads(msg["data"])
            if event["kind"] == "location":
                state["pos"] = (event["lat"], event["lng"])  # no database work for a plain position update
            else:
                state = await load_state(order_id)
            yield sse("update", view(order_id, state))
            last_sent = time.time()
    finally:
        await pubsub.unsubscribe()
        await pubsub.aclose()


@router.get("/{order_id}/track")
async def track(order_id: UUID, request: Request, token: str | None = Query(None)):
    """SSE stream. Browsers' EventSource cannot send headers, so ?token=<jwt> is accepted as well."""
    header = request.headers.get("authorization", "")
    user = decode_token(token or (header[7:] if header.lower().startswith("bearer ") else None))
    o = await db.pool.fetchrow("SELECT * FROM orders WHERE id = $1", order_id)
    if not o:
        raise AppError(404, "ORDER_NOT_FOUND", "No such order")
    if not is_party(user, o):
        raise AppError(403, "FORBIDDEN", "This order is not yours")
    return StreamingResponse(stream(order_id), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
