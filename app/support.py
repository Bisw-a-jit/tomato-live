"""AI support: answers "where is my order?" / "why is it late?" strictly from tool results,
plus a rule-based delay classifier that ops can query. The classifier is plain code on
purpose: the same facts must always give the same reason."""
import json
import logging
import re
from collections import Counter
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import AliasChoices, BaseModel, Field

from app import config, db, ratelimit
from app.auth import require
from app.dispatch import online_riders_near
from app.errors import AppError
from app.orders import is_party
from app.tracking import eta_seconds, load_state

log = logging.getLogger("support")
router = APIRouter(tags=["support"])

# ---------- delay classification ----------
SLA_MINUTES = 40  # whole-order promise
# (stage, starts at event, ends at event, reason code, minutes allowed)
STAGES = [
    ("payment", "PLACED", "PAID", "PAYMENT_PENDING", 5),
    ("prep", "ACCEPTED", "READY", "RESTAURANT_SLOW", 15),
    ("rider_search", "READY", "RIDER_ASSIGNED", "NO_RIDER_AVAILABLE", 5),
    ("pickup", "RIDER_ASSIGNED", "PICKED_UP", "RIDER_SLOW_TO_RESTAURANT", 10),
    ("transit", "PICKED_UP", "DELIVERED", "RIDER_SLOW_IN_TRANSIT", 20),
]
EXPLAIN = {
    "PAYMENT_PENDING": "the payment has not been confirmed yet, so the restaurant has not started",
    "RESTAURANT_SLOW": "the restaurant is taking longer than usual to prepare the food",
    "NO_RIDER_AVAILABLE": "the food is ready but every nearby rider is busy",
    "RIDER_NOT_ACCEPTING": "the food is ready but the riders we offered it to did not accept in time",
    "NO_RIDERS_ONLINE_NEARBY": "the food is ready but no rider is online near the restaurant right now",
    "RIDER_SLOW_TO_RESTAURANT": "the rider is taking longer than expected to reach the restaurant",
    "RIDER_SLOW_IN_TRANSIT": "the rider is taking longer than expected on the way to you",
    "OVERALL_SLA_EXCEEDED": "the order has now taken longer than our delivery promise",
    "ON_TRACK": "nothing is running behind",
    "CANCELLED": "the order was cancelled",
}


def classify(facts: dict) -> dict:
    """facts: status, minutes_in_stage {stage: minutes}, total_minutes, expired_offers, riders_online_nearby."""
    if facts["status"] == "CANCELLED":
        return {"late": False, "reason": "CANCELLED", "explanation": EXPLAIN["CANCELLED"]}
    worst, worst_ratio = None, 1.0
    for stage, _, _, reason, allowed in STAGES:
        minutes = facts["minutes_in_stage"].get(stage)
        if minutes is not None and minutes / allowed > worst_ratio:
            worst, worst_ratio = reason, minutes / allowed
    if worst == "NO_RIDER_AVAILABLE":  # say *why* nobody took it
        if facts["expired_offers"] >= 2:
            worst = "RIDER_NOT_ACCEPTING"
        elif facts["riders_online_nearby"] == 0:
            worst = "NO_RIDERS_ONLINE_NEARBY"
    if worst is None and facts["status"] not in ("DELIVERED",) and facts["total_minutes"] > SLA_MINUTES:
        worst = "OVERALL_SLA_EXCEEDED"
    if worst is None:
        return {"late": False, "reason": "ON_TRACK", "explanation": EXPLAIN["ON_TRACK"]}
    return {"late": True, "reason": worst, "explanation": EXPLAIN[worst]}


async def order_facts(order_id) -> dict:
    o = await db.pool.fetchrow(
        "SELECT o.*, r.lat AS rlat, r.lng AS rlng FROM orders o JOIN users r ON r.id = o.restaurant_id "
        "WHERE o.id = $1", order_id)
    rows = await db.pool.fetch("SELECT kind, min(at) AS at FROM order_events WHERE order_id = $1 GROUP BY kind",
                               order_id)
    at = {r["kind"]: r["at"] for r in rows}
    at.setdefault("PLACED", o["created_at"])
    now = datetime.now(timezone.utc)
    finished = o["status"] in ("DELIVERED", "CANCELLED")
    minutes_in_stage = {}
    for stage, start, end, _, _ in STAGES:
        if start in at:
            stop = at.get(end) or (None if finished else now)
            if stop:
                minutes_in_stage[stage] = round((stop - at[start]).total_seconds() / 60, 1)
    end_of_clock = at.get("DELIVERED") or at.get("CANCELLED") or now
    offers = await db.pool.fetchrow(
        "SELECT count(*) FILTER (WHERE status = 'expired') AS expired FROM offers WHERE order_id = $1", order_id)
    nearby = 0
    if o["status"] == "READY" and o["rider_id"] is None:
        nearby = len(await online_riders_near(o["rlat"], o["rlng"]))
    state = await load_state(order_id)
    eta = eta_seconds(state)
    facts = {"status": o["status"], "paid": o["paid"], "minutes_in_stage": minutes_in_stage,
             "total_minutes": round((end_of_clock - at["PLACED"]).total_seconds() / 60, 1),
             "expired_offers": offers["expired"], "riders_online_nearby": nearby}
    verdict = classify(facts)
    rider = None
    if o["rider_id"]:
        lat, lng = state["pos"] if state["pos"] else (None, None)
        rider = {"lat": lat, "lng": lng}
    return {"order_id": str(order_id), "status": o["status"], "paid": o["paid"], "total": float(o["total"]),
            "minutes_since_placed": facts["total_minutes"], "rider_assigned": bool(o["rider_id"]),
            "rider_location": rider, "eta_minutes": None if eta is None else -(-eta // 60),
            "is_late": verdict["late"], "delay_reason": verdict["reason"],
            "delay_explanation": verdict["explanation"], "minutes_in_stage": minutes_in_stage,
            "_customer_id": o["customer_id"], "_restaurant_id": o["restaurant_id"], "_rider_id": o["rider_id"]}


# ---------- the two tools the assistant may call ----------
TOOLS = [
    {"name": "get_order_details",
     "description": "Get the real, current data for one order: status, payment, rider, ETA, whether it is late and why.",
     "input_schema": {"type": "object", "properties": {"order_id": {"type": "string"}}, "required": ["order_id"]}},
    {"name": "list_my_orders",
     "description": "List the customer's most recent orders (newest first) with order id and status.",
     "input_schema": {"type": "object", "properties": {}}},
]


async def run_tool(name: str, args: dict, user: dict) -> dict:
    """Tools run with the *caller's* permissions, whatever order id the model asks for."""
    if name == "list_my_orders":
        if user["role"] != "customer":
            return {"orders": []}
        rows = await db.pool.fetch("SELECT id, status, created_at FROM orders WHERE customer_id = $1 "
                                   "ORDER BY created_at DESC LIMIT 5", user["sub"])
        return {"orders": [{"order_id": str(r["id"]), "status": r["status"]} for r in rows]}
    if name == "get_order_details":
        try:
            oid = UUID(str(args.get("order_id")))
        except ValueError:
            return {"error": "invalid order id"}
        row = await db.pool.fetchrow("SELECT * FROM orders WHERE id = $1", oid)
        if not row or not is_party(user, row):
            return {"error": "order not found"}  # same answer for 'missing' and 'not yours'
        facts = await order_facts(oid)
        return {k: v for k, v in facts.items() if not k.startswith("_")}
    return {"error": "unknown tool"}


# ---------- answering ----------
STATUS_PHRASE = {
    "PLACED": "has been placed and is waiting for payment to be confirmed",
    "ACCEPTED": "is confirmed and the restaurant is preparing it",
    "READY": "is ready at the restaurant",
    "PICKED_UP": "has been picked up and is on its way to you",
    "DELIVERED": "has been delivered",
    "CANCELLED": "was cancelled",
}
STATUS_WORDS = {"PLACED": ["placed"], "ACCEPTED": ["accepted", "confirmed", "preparing"], "READY": ["ready"],
                "PICKED_UP": ["picked up", "on its way", "on the way"], "DELIVERED": ["delivered"],
                "CANCELLED": ["cancel"]}
LATE_INTENT = re.compile(r"\b(late|delay|delayed|slow|why|taking so long|stuck)\b", re.I)


def rules_answer(question: str, d: dict) -> str:
    base = f"Your order {d['order_id'][:8]} {STATUS_PHRASE[d['status']]}."
    if d["status"] == "READY":
        base = base[:-1] + (", and a rider is on the way to collect it." if d["rider_assigned"]
                            else ", and we are finding a rider for it.")
    if LATE_INTENT.search(question):
        if d["is_late"]:
            return f"{base} It is running late because {d['delay_explanation']}."
        if d["status"] in ("DELIVERED", "CANCELLED"):
            return base
        return f"{base} It is not running late right now: {d['delay_explanation']}."
    eta = f" Estimated arrival in about {d['eta_minutes']} minutes." if d["eta_minutes"] and d["status"] not in ("DELIVERED", "CANCELLED") else ""
    return base + eta


SYSTEM = (
    "You are Tomato's customer support assistant for food delivery. "
    "Answer ONLY from data returned by your tools. Always call a tool before answering. "
    "Never guess or invent a status, time, rider detail or reason. If a tool returns an error or no orders, "
    "say you could not find the order. If is_late is false, say the order is not late; if true, give the "
    "delay_explanation. Keep the answer to two or three short sentences in plain language."
)


def get_client():
    if not config.ANTHROPIC_API_KEY:
        return None
    from anthropic import AsyncAnthropic
    return AsyncAnthropic(api_key=config.ANTHROPIC_API_KEY, timeout=20, max_retries=1)


async def llm_answer(client, question: str, order_id, user: dict):
    """Returns (text, tool_calls, details) or None when the model's answer cannot be trusted."""
    prompt = question if order_id is None else f"{question}\n\n(The customer is asking about order {order_id}.)"
    messages, calls, details = [{"role": "user", "content": prompt}], [], None
    for _ in range(5):
        resp = await client.messages.create(model=config.ANTHROPIC_MODEL, max_tokens=400, system=SYSTEM,
                                            tools=TOOLS, messages=messages)
        if resp.stop_reason != "tool_use":
            text = "".join(b.text for b in resp.content if b.type == "text").strip()
            break
        messages.append({"role": "assistant", "content": resp.content})
        results = []
        for block in resp.content:
            if block.type == "tool_use":
                out = await run_tool(block.name, block.input, user)
                calls.append({"name": block.name, "input": block.input})
                if block.name == "get_order_details" and "status" in out:
                    details = out
                results.append({"type": "tool_result", "tool_use_id": block.id, "content": json.dumps(out)})
        messages.append({"role": "user", "content": results})
    else:
        return None
    if not calls or not text:
        return None  # answered without looking anything up: not allowed
    if details:
        low, status = text.lower(), details["status"]
        claims = re.findall(r"\b(?:has been|was|is|already)\s+(delivered|cancel+ed)\b", low)
        wrong = [c for c in claims if (c == "delivered" and status != "DELIVERED")
                 or (c.startswith("cancel") and status != "CANCELLED")]
        if wrong:
            return None  # contradicts the data
        if not any(w in low for w in STATUS_WORDS[status]):
            text += f" (Current status: {status.replace('_', ' ').lower()}.)"
    return text, calls, details


class Ask(BaseModel):
    question: str = Field(min_length=1, max_length=500,
                          validation_alias=AliasChoices("question", "message", "query", "text"))
    order_id: UUID | None = None


@router.post("/api/support/ask")
async def ask(body: Ask, user: dict = Depends(require("customer", "admin"))):
    await ratelimit.hit(f"support:{user['sub']}", 20)
    if body.order_id:
        row = await db.pool.fetchrow("SELECT * FROM orders WHERE id = $1", body.order_id)
        if not row:
            raise AppError(404, "ORDER_NOT_FOUND", "No such order")
        if not is_party(user, row):
            raise AppError(403, "FORBIDDEN", "This order is not yours")

    result = None
    client = get_client()
    if client:
        try:
            result = await llm_answer(client, body.question, body.order_id, user)
        except Exception:
            log.exception("LLM support failed, using the rule-based answer")
    mode = "llm"
    if result is None:  # no key, model error, or an untrustworthy answer: answer from the data directly
        mode, calls, order_id = "rules", [], body.order_id
        if order_id is None:
            listing = await run_tool("list_my_orders", {}, user)
            calls.append({"name": "list_my_orders", "input": {}})
            order_id = listing["orders"][0]["order_id"] if listing["orders"] else None
        details = None
        if order_id:
            details = await run_tool("get_order_details", {"order_id": str(order_id)}, user)
            calls.append({"name": "get_order_details", "input": {"order_id": str(order_id)}})
        if not details or "status" not in details:
            return {"answer": "I could not find an order to look up for you.", "order_id": None, "status": None,
                    "delay": None, "mode": mode, "tool_calls": calls}
        text = rules_answer(body.question, details)
    else:
        text, calls, details = result
    return {"answer": text, "order_id": details["order_id"] if details else None,
            "status": details["status"] if details else None,
            "delay": {"late": details["is_late"], "reason": details["delay_reason"],
                      "explanation": details["delay_explanation"]} if details else None,
            "mode": mode, "tool_calls": calls}


@router.get("/api/admin/delays")
async def delays(user: dict = Depends(require("admin"))):
    """For ops: every unfinished order that is running late, with a reason, plus counts per reason."""
    rows = await db.pool.fetch("SELECT id FROM orders WHERE status NOT IN ('DELIVERED','CANCELLED') "
                               "ORDER BY created_at LIMIT 200")
    late = []
    for r in rows:
        f = await order_facts(r["id"])
        if f["is_late"]:
            late.append({"order_id": f["order_id"], "status": f["status"], "reason": f["delay_reason"],
                         "explanation": f["delay_explanation"], "minutes_since_placed": f["minutes_since_placed"]})
    return {"checked": len(rows), "late": len(late), "by_reason": dict(Counter(x["reason"] for x in late)),
            "orders": late}
