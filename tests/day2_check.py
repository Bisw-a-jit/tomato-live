"""Live checks for orders + payments. Usage: python tests/day2_check.py [base_url] [webhook_secret]"""
import hashlib, hmac, json, sys, time, urllib.error, urllib.request, uuid
from concurrent.futures import ThreadPoolExecutor

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
SECRET = sys.argv[2] if len(sys.argv) > 2 else "whsec_aiopen_r2_test"
failures = 0


def call(method, path, body=None, token=None, headers=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    h = {"content-type": "application/json", **(headers or {})}
    if token:
        h["authorization"] = "Bearer " + token
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def sign(raw, t=None, secret=SECRET):
    t = int(time.time()) if t is None else t
    return f"t={t},v1=" + hmac.new(secret.encode(), f"{t}.".encode() + raw, hashlib.sha256).hexdigest()


def webhook(event, sig=None, t=None):
    raw = json.dumps(event).encode()
    return call("POST", "/api/payments/webhook", raw=raw, headers={"X-Signature": sig or sign(raw, t)})


def check(name, ok, got=""):
    global failures
    failures += 0 if ok else 1
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else f"   got: {got}"))


_, actors = call("POST", "/api/eval/actors", {"riders": 1, "restaurants": 1, "customers": 2,
                                              "near": {"lat": 17.4, "lng": 78.48}})
cust, other = actors["customers"]
rest, rider = actors["restaurants"][0], actors["riders"][0]
order = {"restaurant_id": rest["id"], "items": [{"name": "biryani", "quantity": 2, "price": 150}]}

s, o = call("POST", "/api/orders", order, cust["token"], {"Idempotency-Key": "k1"})
check("create order -> 201 PLACED total 300", s == 201 and o["status"] == "PLACED" and o["total"] == 300, (s, o))
oid = o["id"]
s, o2 = call("POST", "/api/orders", order, cust["token"], {"Idempotency-Key": "k1"})
check("same key + same body -> same order (200)", s == 200 and o2["id"] == oid, (s, o2))
s, e = call("POST", "/api/orders", {**order, "total": 5}, cust["token"], {"Idempotency-Key": "k1"})
check("same key + different body -> 422", s == 422 and e["error"]["code"] == "IDEMPOTENCY_KEY_REUSED", (s, e))
with ThreadPoolExecutor(10) as ex:
    results = list(ex.map(lambda _: call("POST", "/api/orders", order, cust["token"],
                                         {"Idempotency-Key": "race-1"}), range(10)))
check("10 parallel requests, one key -> exactly 1 order", len({r[1]["id"] for r in results}) == 1, results[:2])
s, e = call("POST", "/api/orders", {"restaurant_id": "nope"}, cust["token"])
check("bad body -> 422 in our error format", s == 422 and e["error"]["code"] == "VALIDATION_ERROR", (s, e))
s, e = call("POST", "/api/orders", order, rest["token"])
check("restaurant cannot place orders -> 403", s == 403, (s, e))
s, e = call("GET", f"/api/orders/{oid}", token=other["token"])
check("another customer cannot read it -> 403", s == 403, (s, e))
s, e = call("POST", f"/api/orders/{oid}/status", {"status": "ACCEPTED"}, rest["token"])
check("accept before payment -> 409 PAYMENT_REQUIRED", s == 409 and e["error"]["code"] == "PAYMENT_REQUIRED", (s, e))

event = {"id": "evt_" + uuid.uuid4().hex, "type": "payment.succeeded", "data": {"order_id": oid, "amount": 300}}
s, e = webhook(event, sig="t=1,v1=deadbeef")
check("forged signature -> 401", s == 401, (s, e))
s, e = webhook(event, t=int(time.time()) - 3600)
check("correctly signed but old (replay) -> 401", s == 401 and e["error"]["code"] == "WEBHOOK_EXPIRED", (s, e))
s, e = webhook({**event, "id": "evt_bad_" + uuid.uuid4().hex, "data": {"order_id": oid, "amount": 1}})
check("wrong amount -> 422", s == 422, (s, e))
s, e = webhook(event)
check("valid webhook -> 200", s == 200 and e["duplicate"] is False, (s, e))
s, e = webhook(event)
check("same event again -> 200 duplicate, no second effect", s == 200 and e["duplicate"] is True, (s, e))
s, o = call("GET", f"/api/orders/{oid}", token=cust["token"])
check("order is now paid + ACCEPTED", o["paid"] and o["status"] == "ACCEPTED", o)

s, o = call("POST", f"/api/orders/{oid}/status", {"status": "ACCEPTED"}, rest["token"])
check("restaurant confirms accepted order -> 200 no-op", s == 200 and o["status"] == "ACCEPTED", (s, o))
s, e = call("POST", f"/api/orders/{oid}/status", {"status": "DELIVERED"}, rest["token"])
check("ACCEPTED -> DELIVERED is illegal -> 409", s == 409 and e["error"]["code"] == "ILLEGAL_TRANSITION", (s, e))
s, o = call("POST", f"/api/orders/{oid}/status", {"status": "READY"}, rest["token"])
check("restaurant -> READY", s == 200 and o["status"] == "READY", (s, o))
s, e = call("POST", f"/api/orders/{oid}/status", {"status": "PICKED_UP"}, rider["token"])
check("rider who is not assigned cannot pick up -> 403", s == 403, (s, e))
s, e = call("POST", f"/api/orders/{oid}/status", {"status": "CANCELLED"}, cust["token"])
check("customer cannot cancel a READY order -> 403", s == 403, (s, e))
s, o = call("POST", f"/api/orders/{oid}/status", {"status": "CANCELLED"}, rest["token"])
check("restaurant cancels READY order", s == 200 and o["status"] == "CANCELLED", (s, o))
s, e = call("POST", f"/api/orders/{oid}/status", {"status": "READY"}, rest["token"])
check("cancelled order cannot move on -> 409", s == 409, (s, e))
print("\nALL PASSED" if not failures else f"\n{failures} FAILED")
sys.exit(1 if failures else 0)
