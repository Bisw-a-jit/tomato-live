import hashlib
import json
from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Response
from pydantic import AliasChoices, BaseModel, Field, model_validator

from app import db, dispatch, events
from app.auth import require
from app.errors import AppError

router = APIRouter(prefix="/api/orders", tags=["orders"])

# ---- the state machine: one table says what is legal, one says who may do it ----
LEGAL = {
    "PLACED": {"ACCEPTED", "CANCELLED"},
    "ACCEPTED": {"READY", "CANCELLED"},
    "READY": {"PICKED_UP", "CANCELLED"},
    "PICKED_UP": {"DELIVERED"},
    "DELIVERED": set(),
    "CANCELLED": set(),
}
ACTORS = {
    "PLACED": set(),
    "ACCEPTED": {"restaurant", "admin"},
    "READY": {"restaurant", "admin"},
    "PICKED_UP": {"rider", "admin"},
    "DELIVERED": {"rider", "admin"},
    "CANCELLED": {"customer", "restaurant", "admin"},
}
CUSTOMER_CAN_CANCEL_FROM = {"PLACED", "ACCEPTED"}  # not once the food is ready


class Item(BaseModel):
    name: str = Field("item", max_length=100)
    quantity: int = Field(1, ge=1, le=100, validation_alias=AliasChoices("quantity", "qty"))
    price: Decimal = Field(gt=0, le=100000, validation_alias=AliasChoices("price", "unit_price"))


class NewOrder(BaseModel):
    restaurant_id: UUID
    items: list[Item] = Field(default_factory=list, max_length=50)
    total: Decimal | None = Field(None, gt=0, le=10_000_000)
    lat: float | None = Field(None, ge=-85, le=85)
    lng: float | None = Field(None, ge=-180, le=180)

    @model_validator(mode="after")
    def needs_an_amount(self):
        if self.total is None and not self.items:
            raise ValueError("send either items or total")
        return self


class StatusChange(BaseModel):
    status: Literal["PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"]


def order_json(r) -> dict:
    total = r["total"]
    return {
        "id": str(r["id"]),
        "status": r["status"],
        "total": int(total) if total == total.to_integral_value() else float(total),
        "paid": r["paid"],
        "customer_id": str(r["customer_id"]),
        "restaurant_id": str(r["restaurant_id"]),
        "rider_id": str(r["rider_id"]) if r["rider_id"] else None,
        "items": json.loads(r["items"]),
        "delivery": {"lat": r["lat"], "lng": r["lng"]},
        "created_at": r["created_at"].isoformat(),
    }


def is_party(user: dict, o, has_offer: bool = False) -> bool:
    uid, role = user["sub"], user["role"]
    return (
        role == "admin"
        or (role == "customer" and str(o["customer_id"]) == uid)
        or (role == "restaurant" and str(o["restaurant_id"]) == uid)
        or (role == "rider" and (str(o["rider_id"]) == uid or has_offer))
    )


@router.post("", status_code=201)
async def create_order(
    body: NewOrder,
    response: Response,
    idempotency_key: str | None = Header(None, max_length=200),
    user: dict = Depends(require("customer")),
):
    request_hash = hashlib.sha256(
        json.dumps(body.model_dump(mode="json"), sort_keys=True).encode()).hexdigest()
    async with db.pool.acquire() as con, con.transaction():
        if idempotency_key:
            # Same customer + same key = one at a time. The lock is released at commit,
            # so a parallel duplicate waits, then finds the order the first one made.
            await con.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
                              f"{user['sub']}:{idempotency_key}")
            seen = await con.fetchrow(
                "SELECT o.*, k.request_hash FROM idempotency_keys k JOIN orders o ON o.id = k.order_id "
                "WHERE k.customer_id = $1 AND k.key = $2", user["sub"], idempotency_key)
            if seen:
                if seen["request_hash"] != request_hash:
                    raise AppError(422, "IDEMPOTENCY_KEY_REUSED",
                                   "This Idempotency-Key was already used with a different request")
                response.status_code = 200
                response.headers["Idempotent-Replayed"] = "true"
                return order_json(seen)

        if not await con.fetchval("SELECT 1 FROM users WHERE id = $1 AND role = 'restaurant'",
                                  body.restaurant_id):
            raise AppError(404, "RESTAURANT_NOT_FOUND", "No such restaurant")

        lat, lng = body.lat, body.lng
        if lat is None or lng is None:  # fall back to the customer's saved location
            home = await con.fetchrow("SELECT lat, lng FROM users WHERE id = $1", user["sub"])
            lat, lng = home["lat"], home["lng"]
        if lat is None or lng is None:
            raise AppError(422, "VALIDATION_ERROR", "Send lat and lng for the delivery location")

        total = body.total if body.total is not None else sum(i.price * i.quantity for i in body.items)
        order = await con.fetchrow(
            "INSERT INTO orders (customer_id, restaurant_id, total, items, lat, lng) "
            "VALUES ($1,$2,$3,$4::jsonb,$5,$6) RETURNING *",
            user["sub"], body.restaurant_id, total,
            json.dumps(body.model_dump(mode="json")["items"]), lat, lng)
        await con.execute("INSERT INTO order_events (order_id, kind) VALUES ($1, 'PLACED')", order["id"])
        if idempotency_key:
            await con.execute(
                "INSERT INTO idempotency_keys (customer_id, key, request_hash, order_id) VALUES ($1,$2,$3,$4)",
                user["sub"], idempotency_key, request_hash, order["id"])
    return order_json(order)


@router.get("/{order_id}")
async def get_order(order_id: UUID,
                    user: dict = Depends(require("customer", "restaurant", "rider", "admin"))):
    o = await db.pool.fetchrow("SELECT * FROM orders WHERE id = $1", order_id)
    if not o:
        raise AppError(404, "ORDER_NOT_FOUND", "No such order")
    has_offer = user["role"] == "rider" and await db.pool.fetchval(
        "SELECT 1 FROM offers WHERE order_id = $1 AND rider_id = $2", order_id, user["sub"])
    if not is_party(user, o, bool(has_offer)):
        raise AppError(403, "FORBIDDEN", "This order is not yours")
    return order_json(o)


@router.post("/{order_id}/status")
async def change_status(order_id: UUID, body: StatusChange,
                        user: dict = Depends(require("customer", "restaurant", "rider", "admin"))):
    new, role = body.status, user["role"]
    async with db.pool.acquire() as con, con.transaction():
        o = await con.fetchrow("SELECT * FROM orders WHERE id = $1 FOR UPDATE", order_id)  # row lock
        if not o:
            raise AppError(404, "ORDER_NOT_FOUND", "No such order")
        if not is_party(user, o):
            raise AppError(403, "FORBIDDEN", "This order is not yours")
        old = o["status"]

        # A paid order is accepted automatically (see payments.py); the restaurant
        # confirming it again is harmless, so it is a no-op instead of an error.
        if new == "ACCEPTED" and old == "ACCEPTED" and o["paid"] and role in ("restaurant", "admin"):
            return order_json(o)

        if new not in LEGAL[old]:
            raise AppError(409, "ILLEGAL_TRANSITION", f"Cannot move an order from {old} to {new}")
        if role not in ACTORS[new]:
            raise AppError(403, "FORBIDDEN", f"A {role} cannot set an order to {new}")
        if role == "customer" and old not in CUSTOMER_CAN_CANCEL_FROM:
            raise AppError(403, "FORBIDDEN", "Customers can only cancel before the food is ready")
        if role == "rider" and str(o["rider_id"]) != user["sub"]:
            raise AppError(403, "FORBIDDEN", "You are not this order's rider")
        if new == "ACCEPTED" and not o["paid"]:
            raise AppError(409, "PAYMENT_REQUIRED", "The order cannot be accepted before payment succeeds")
        if new == "PICKED_UP" and o["rider_id"] is None:
            raise AppError(409, "NO_RIDER_ASSIGNED", "No rider has accepted this order yet")

        updated = await con.fetchrow(
            "UPDATE orders SET status = $2, updated_at = now() WHERE id = $1 RETURNING *", order_id, new)
        await con.execute("INSERT INTO order_events (order_id, kind) VALUES ($1, $2)", order_id, new)

        if new == "CANCELLED":
            await con.execute(
                "UPDATE offers SET status = 'cancelled' WHERE order_id = $1 AND status IN ('pending','accepted')",
                order_id)
        if new in ("DELIVERED", "CANCELLED") and o["rider_id"]:  # the rider has a free slot again
            await con.execute(
                "UPDATE users SET active_orders = active_orders - 1 WHERE id = $1 AND active_orders > 0",
                o["rider_id"])
    if new == "READY":  # after commit, so the worker is guaranteed to see the READY order
        await dispatch.enqueue(order_id)
    if new in ("DELIVERED", "CANCELLED") and o["rider_id"]:
        await db.redis.srem(f"rider:orders:{o['rider_id']}", str(order_id))  # stop sending this rider's pings here
    await events.publish(order_id, "status")
    return order_json(updated)
