"""Tiny publish helper: one Redis pub/sub channel per order. Tracking streams listen on it."""
import json
import logging

from app import db

log = logging.getLogger("events")


async def publish(order_id, kind: str, **data) -> None:
    """kind: 'status' / 'assigned' (reload the order) or 'location' (carries lat, lng).
    Never lets a Redis hiccup break the request that triggered it."""
    try:
        await db.redis.publish(f"track:{order_id}", json.dumps({"kind": kind, **data}))
    except Exception:
        log.exception("could not publish tracking event")
