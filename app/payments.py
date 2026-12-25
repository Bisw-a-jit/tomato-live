import hashlib
import hmac
import json
import time
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Header, Request
from pydantic import BaseModel, Field, ValidationError

from app import config, db, events
from app.errors import AppError

router = APIRouter(prefix="/api/payments", tags=["payments"])
TOLERANCE_SECONDS = 300  # older signed requests are treated as replays


class Event(BaseModel):
    id: str = Field(min_length=1, max_length=200)
    type: str = Field(max_length=100)
    data: dict


class PaymentData(BaseModel):
    order_id: UUID
    amount: Decimal = Field(gt=0)


def check_signature(header: str | None, raw: bytes) -> None:
    bad = AppError(401, "INVALID_SIGNATURE", "Webhook signature is missing or invalid")
    if not header:
        raise bad
    try:
        parts = dict(p.split("=", 1) for p in header.split(","))
        sent_at, signature = int(parts["t"]), parts["v1"]
    except (ValueError, KeyError):
        raise bad
    expected = hmac.new(config.WEBHOOK_SECRET.encode(), f"{sent_at}.".encode() + raw,
                        hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature.lower()):  # constant-time compare
        raise bad
    if abs(time.time() - sent_at) > TOLERANCE_SECONDS:  # signed correctly but too old
        raise AppError(401, "WEBHOOK_EXPIRED", "Webhook timestamp is too old")


@router.post("/webhook")
async def webhook(request: Request, x_signature: str | None = Header(None)):
    raw = await request.body()  # the signature covers the exact bytes, so verify before parsing
    check_signature(x_signature, raw)
    try:
        event = Event.model_validate(json.loads(raw))
        if event.type != "payment.succeeded":
            return {"received": True, "ignored": True}
        data = PaymentData.model_validate(event.data)
    except (ValueError, ValidationError):
        raise AppError(422, "VALIDATION_ERROR", "Invalid webhook payload")

    async with db.pool.acquire() as con, con.transaction():
        order = await con.fetchrow("SELECT * FROM orders WHERE id = $1 FOR UPDATE", data.order_id)
        if not order:
            raise AppError(404, "ORDER_NOT_FOUND", "No such order")
        if data.amount != order["total"]:
            raise AppError(422, "AMOUNT_MISMATCH", "Paid amount does not match the order total")
        # (event id, order id) is unique: the same event can only be processed once for an order.
        first_time = await con.fetchval(
            "INSERT INTO payment_events (id, order_id) VALUES ($1, $2) "
            "ON CONFLICT (id, order_id) DO NOTHING RETURNING id", event.id, data.order_id)
        if first_time is None:
            return {"received": True, "duplicate": True}
        if not order["paid"]:
            await con.execute("INSERT INTO order_events (order_id, kind) VALUES ($1, 'PAID')", data.order_id)
            if order["status"] == "PLACED":
                await con.execute("INSERT INTO order_events (order_id, kind) VALUES ($1, 'ACCEPTED')", data.order_id)
            await con.execute(
                "UPDATE orders SET paid = true, updated_at = now(), "
                "status = CASE WHEN status = 'PLACED' THEN 'ACCEPTED' ELSE status END WHERE id = $1",
                data.order_id)
    await events.publish(data.order_id, "status")
    return {"received": True, "duplicate": False}
