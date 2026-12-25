"""Dispatch: a Redis queue of order ids, N async workers, and a 1-second sweeper.

Why a sweeper? Redis holds only a convenience queue. Postgres is the truth. Every few
seconds the sweeper re-queues anything that needs a rider (expired offers, READY orders
nobody has been offered to), so a lost queue entry or a restart can never strand an order.
"""
import asyncio
import logging
import time

from app import config, db, events

log = logging.getLogger("dispatch")
GEO, SEEN = "riders:geo", "riders:seen"          # rider positions, rider last-ping times
SEEDED = "riders:seeded"                         # riders placed by the test hook that have never pinged
QUEUE, QUEUED = "dispatch:queue", "dispatch:queued"
REOFFER_COOLDOWN_SECONDS = 60                    # don't re-offer an order to the same rider sooner


async def enqueue(order_id) -> None:
    oid = str(order_id)
    if await db.redis.sadd(QUEUED, oid):         # already queued? then nothing to do
        await db.redis.lpush(QUEUE, oid)


async def online_riders_near(lat: float, lng: float) -> list[str]:
    """Rider ids inside the radius, nearest first, who pinged recently."""
    found = await db.redis.geosearch(GEO, longitude=lng, latitude=lat, radius=config.DISPATCH_RADIUS_KM,
                                     unit="km", sort="ASC", count=100, withdist=True)
    ids = [member for member, _ in found]
    if not ids:
        return []
    seen = await db.redis.zmscore(SEEN, ids)
    cutoff = time.time() - config.RIDER_OFFLINE_SECONDS
    online = [i for i, t in zip(ids, seen) if t is not None and t >= cutoff]
    if not online:
        return []
    ghost = await db.redis.smismember(SEEDED, online)
    # Riders who really pinged come first (nearest first); never-pinged seeded riders are only a fallback.
    return [i for i, g in zip(online, ghost) if not g] + [i for i, g in zip(online, ghost) if g]


async def dispatch_order(order_id: str) -> None:
    """Offer one READY order to the nearest eligible rider. Safe to run twice at once."""
    async with db.pool.acquire() as con, con.transaction():
        if not await con.fetchval("SELECT pg_try_advisory_xact_lock(hashtextextended($1::text, 1))", order_id):
            return  # another worker is on this order right now
        order = await con.fetchrow(
            "SELECT o.status, o.rider_id, r.lat, r.lng FROM orders o JOIN users r ON r.id = o.restaurant_id "
            "WHERE o.id = $1", order_id)
        if not order or order["status"] != "READY" or order["rider_id"] is not None:
            return
        await con.execute("UPDATE offers SET status = 'expired' "
                          "WHERE order_id = $1 AND status = 'pending' AND expires_at <= now()", order_id)
        if await con.fetchval("SELECT 1 FROM offers WHERE order_id = $1 AND status = 'pending'", order_id):
            return  # someone is already holding a live offer
        nearby = await online_riders_near(order["lat"], order["lng"])
        if not nearby:
            return  # the sweeper will try again shortly
        rows = await con.fetch(
            "SELECT u.id FROM users u WHERE u.id = ANY($1::uuid[]) AND u.role = 'rider' "
            # free slots = capacity - jobs in hand - offers they are currently holding
            "AND u.capacity - u.active_orders - (SELECT count(*) FROM offers f WHERE f.rider_id = u.id "
            "    AND f.status = 'pending' AND f.expires_at > now()) > 0 "
            "AND NOT EXISTS (SELECT 1 FROM offers x WHERE x.order_id = $2 AND x.rider_id = u.id "
            "    AND (x.status IN ('pending','accepted') "
            "         OR x.expires_at > now() - make_interval(secs => $3)))",
            nearby, order_id, float(REOFFER_COOLDOWN_SECONDS))
        eligible = {str(r["id"]) for r in rows}
        rider = next((r for r in nearby if r in eligible), None)  # keeps nearest-first order
        if rider is None:
            return
        # The unique index allows one live offer per order; losing this race just means "skip".
        await con.fetchval(
            "INSERT INTO offers (order_id, rider_id, expires_at) "
            "VALUES ($1, $2, now() + make_interval(secs => $3)) ON CONFLICT DO NOTHING RETURNING id",
            order_id, rider, config.OFFER_TTL_SECONDS)


async def worker() -> None:
    while True:
        try:
            item = await db.redis.brpop(QUEUE, timeout=2)
            if item:
                order_id = item[1]
                await db.redis.srem(QUEUED, order_id)
                await dispatch_order(order_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("dispatch worker error")
            await asyncio.sleep(0.5)


async def sweeper() -> None:
    tick = 0
    while True:
        try:
            tick += 1
            expired = await db.pool.fetch(
                "UPDATE offers SET status = 'expired' WHERE status = 'pending' AND expires_at <= now() "
                "RETURNING order_id")
            for r in expired:
                await enqueue(r["order_id"])
            if tick % 3 == 0:  # orders that still need a rider (no riders were free, queue lost, ...)
                needy = await db.pool.fetch(
                    "SELECT o.id FROM orders o WHERE o.status = 'READY' AND o.rider_id IS NULL "
                    "AND NOT EXISTS (SELECT 1 FROM offers f WHERE f.order_id = o.id AND f.status = 'pending') "
                    # oldest first, and only a batch per pass: when riders are all busy, retrying hundreds of
                    # waiting orders every 3 s would burn CPU for nothing
                    "ORDER BY o.updated_at LIMIT 60")
                for r in needy:
                    await enqueue(r["id"])
            if tick % 10 == 0:  # give up on orders that no rider has taken for too long
                stuck = await db.pool.fetch(
                    "UPDATE orders SET status = 'CANCELLED', updated_at = now() "
                    "WHERE status = 'READY' AND rider_id IS NULL "
                    "AND updated_at < now() - make_interval(secs => $1) RETURNING id",
                    config.GIVE_UP_MINUTES * 60)
                for r in stuck:  # the UPDATE re-checks rider_id after waiting for any accept in progress
                    await db.pool.execute("INSERT INTO order_events (order_id, kind) VALUES ($1, 'CANCELLED')", r["id"])
                    await db.pool.execute("UPDATE offers SET status = 'cancelled' "
                                          "WHERE order_id = $1 AND status IN ('pending','accepted')", r["id"])
                    await events.publish(r["id"], "status")
            if tick % 10 == 0:  # forget riders that went silent
                stale = await db.redis.zrangebyscore(SEEN, "-inf", time.time() - config.RIDER_OFFLINE_SECONDS)
                if stale:
                    await db.redis.zrem(GEO, *stale)
                    await db.redis.zrem(SEEN, *stale)
                    await db.redis.srem(SEEDED, *stale)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("sweeper error")
        await asyncio.sleep(1)


def start() -> list[asyncio.Task]:
    tasks = [asyncio.create_task(worker()) for _ in range(config.DISPATCH_WORKERS)]
    tasks.append(asyncio.create_task(sweeper()))
    return tasks
