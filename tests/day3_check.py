"""Dispatch + location checks.  python tests/day3_check.py [base_url] [offer_ttl_seconds] [offline_seconds]
Pass the offline seconds only if the server runs with a short RIDER_OFFLINE_SECONDS (else it waits 60s+)."""
import atexit, sys, threading, time
from concurrent.futures import ThreadPoolExecutor
from helpers import Api, wait_for

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
TTL = float(sys.argv[2]) if len(sys.argv) > 2 else 30
OFFLINE = float(sys.argv[3]) if len(sys.argv) > 3 else None
api, failures = Api(BASE), 0
atexit.register(lambda: api.cleanup())  # runs even if the script crashes, so no orders are left behind
LAT, LNG = 17.40, 78.48


live = {}  # riders that keep pinging every 2s, like a real app would
def keep(r, lat, lng):
    live[r["id"]] = (r, lat, lng); api.ping(r, lat, lng)
def keepalive():
    while True:
        for r, lat, lng in list(live.values()):
            api.ping(r, lat, lng)
        time.sleep(2)
threading.Thread(target=keepalive, daemon=True).start()


def check(name, ok, got=""):
    global failures
    failures += 0 if ok else 1
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else f"   got: {got}"))


# 1-4: nearest first, timeout moves on, late accept refused, winner gets the order
a = api.actors(riders=4, capacity=2)
cust, rest = a["customers"][0], a["restaurants"][0]
near_r, mid_r, far_r, ghost = a["riders"]  # ghost: created at the restaurant's exact spot but never pings
keep(near_r, LAT + 0.001, LNG); keep(mid_r, LAT + 0.01, LNG); keep(far_r, LAT + 0.02, LNG)
oid = api.ready_order(cust, rest)
first = wait_for(lambda: api.offers(near_r))
check("nearest rider is offered the order first", bool(first) and first[0]["order_id"] == oid, first)
check("farther riders get nothing yet", not api.offers(mid_r) and not api.offers(far_r))
check("a never-pinged placeholder rider is not preferred over real ones", not api.offers(ghost))
second = wait_for(lambda: api.offers(mid_r), timeout=TTL + 15)
check(f"no accept in {TTL:g}s -> offer moves to the next rider", bool(second) and second[0]["order_id"] == oid, second)
check("the first rider's offer is gone", not api.offers(near_r))
s, e = api.accept(near_r, first[0]["offer_id"])
check("late accept -> 409 OFFER_EXPIRED", s == 409 and e["error"]["code"] == "OFFER_EXPIRED", (s, e))
check("late accept did not assign the order", api.order(cust, oid)["rider_id"] is None)
with ThreadPoolExecutor(10) as ex:
    res = list(ex.map(lambda _: api.accept(mid_r, second[0]["offer_id"]), range(10)))
check("10 parallel accepts of one offer all succeed (idempotent)", all(r[0] == 200 for r in res), [r[0] for r in res])
check("order belongs to the rider who accepted in time", api.order(cust, oid)["rider_id"] == mid_r["id"])
time.sleep(1.5)
check("nobody else is offered it afterwards", not api.offers(far_r) and not api.offers(near_r))

# 5: capacity accounting stays exact (one slot, parallel accepts, then a delivery frees it)
live.clear(); LAT = 18.40  # a different city block of the map, so earlier riders cannot interfere
b = api.actors(riders=1, capacity=1, near=(LAT, LNG))
cust, rest, rider = b["customers"][0], b["restaurants"][0], b["riders"][0]
keep(rider, LAT, LNG)
o1, o2 = api.ready_order(cust, rest), api.ready_order(cust, rest)
offer = wait_for(lambda: api.offers(rider))
check("capacity-1 rider holds only one offer at a time", len(offer) == 1, offer)
with ThreadPoolExecutor(10) as ex:
    list(ex.map(lambda _: api.accept(rider, offer[0]["offer_id"]), range(10)))
time.sleep(4)
second_order = o2 if offer[0]["order_id"] == o1 else o1
check("full rider is not offered a second order", not api.offers(rider))
api.call("POST", f"/api/orders/{offer[0]['order_id']}/status", {"status": "PICKED_UP"}, rider["token"])
api.call("POST", f"/api/orders/{offer[0]['order_id']}/status", {"status": "DELIVERED"}, rider["token"])
nxt = wait_for(lambda: api.offers(rider), timeout=15)
check("after delivery the slot is free again (exact accounting)", bool(nxt) and nxt[0]["order_id"] == second_order, nxt)

# 6: stampede. 6 riders x capacity 2 = 12 slots, 20 orders, riders accept instantly
live.clear(); LAT = 19.40
c = api.actors(riders=6, capacity=2, near=(LAT, LNG))
cust, rest, riders = c["customers"][0], c["restaurants"][0], c["riders"]
for i, r in enumerate(riders):
    keep(r, LAT + 0.001 * i, LNG)
stop = threading.Event()
def auto_accept(r):
    while not stop.is_set():
        for off in api.offers(r):
            api.accept(r, off["offer_id"])
        time.sleep(0.1)
threads = [threading.Thread(target=auto_accept, args=(r,)) for r in riders]
[t.start() for t in threads]
with ThreadPoolExecutor(10) as ex:
    ids = list(ex.map(lambda _: api.ready_order(cust, rest), range(20)))
def snapshot():
    orders = [api.order(cust, i) for i in ids]
    return [o["rider_id"] for o in orders if o["rider_id"]]
wait_for(lambda: len(snapshot()) >= 12, timeout=45)
time.sleep(3)  # give any over-assignment a chance to show up
assigned = snapshot()
stop.set(); [t.join() for t in threads]
per_rider = {r["id"]: assigned.count(r["id"]) for r in riders}
check("no rider carries more than capacity (2)", max(per_rider.values()) <= 2, per_rider)
check("12 slots fill with 20 orders (none lost, none doubled)", len(assigned) == 12, len(assigned))

# 7 (optional): silent riders go offline
if OFFLINE:
    live.clear(); LAT = 20.40
    d = api.actors(riders=1, capacity=2, near=(LAT, LNG))
    cust, rest, rider = d["customers"][0], d["restaurants"][0], d["riders"][0]
    api.ping(rider, LAT, LNG)
    time.sleep(OFFLINE + 3)
    api.ready_order(cust, rest)
    time.sleep(4)
    check(f"rider silent for {OFFLINE:g}s is offline and gets no offer", not api.offers(rider))
    api.ping(rider, LAT, LNG)
    check("after pinging again the rider gets the waiting order", bool(wait_for(lambda: api.offers(rider), 15)))

print("\nALL PASSED" if not failures else f"\n{failures} FAILED")
sys.exit(1 if failures else 0)
