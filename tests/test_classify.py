"""Pure-function tests for the delay classifier. python tests/test_classify.py"""
import os, sys
os.environ.setdefault("JWT_SECRET", "x" * 32); os.environ.setdefault("WEBHOOK_SECRET", "x")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app.support import classify

base = {"status": "READY", "minutes_in_stage": {}, "total_minutes": 10, "expired_offers": 0, "riders_online_nearby": 3}
cases = [
    ("everything on time", {}, False, "ON_TRACK"),
    ("payment stuck 12 min", {"status": "PLACED", "minutes_in_stage": {"payment": 12}}, True, "PAYMENT_PENDING"),
    ("kitchen took 30 min", {"status": "ACCEPTED", "minutes_in_stage": {"payment": 0.1, "prep": 30}}, True, "RESTAURANT_SLOW"),
    ("ready 9 min, riders busy", {"minutes_in_stage": {"prep": 8, "rider_search": 9}}, True, "NO_RIDER_AVAILABLE"),
    ("ready 9 min, 3 offers timed out", {"minutes_in_stage": {"rider_search": 9}, "expired_offers": 3}, True, "RIDER_NOT_ACCEPTING"),
    ("ready 9 min, nobody online", {"minutes_in_stage": {"rider_search": 9}, "riders_online_nearby": 0}, True, "NO_RIDERS_ONLINE_NEARBY"),
    ("rider 25 min to restaurant", {"status": "READY", "minutes_in_stage": {"pickup": 25}}, True, "RIDER_SLOW_TO_RESTAURANT"),
    ("30 min in transit", {"status": "PICKED_UP", "minutes_in_stage": {"transit": 30}}, True, "RIDER_SLOW_IN_TRANSIT"),
    ("worst stage wins (prep 2x, transit 1.2x)", {"status": "PICKED_UP", "minutes_in_stage": {"prep": 31, "transit": 24}}, True, "RESTAURANT_SLOW"),
    ("only the total is over 40 min", {"status": "PICKED_UP", "total_minutes": 45, "minutes_in_stage": {"transit": 10}}, True, "OVERALL_SLA_EXCEEDED"),
    ("cancelled is never 'late'", {"status": "CANCELLED", "minutes_in_stage": {"prep": 99}}, False, "CANCELLED"),
    ("delivered on time", {"status": "DELIVERED", "total_minutes": 35, "minutes_in_stage": {"transit": 10}}, False, "ON_TRACK"),
]
bad = 0
for name, change, late, reason in cases:
    got = classify({**base, **change})
    ok = got["late"] is late and got["reason"] == reason
    bad += not ok
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else f"  got {got}"))
print("\nALL PASSED" if not bad else f"\n{bad} FAILED"); sys.exit(1 if bad else 0)
