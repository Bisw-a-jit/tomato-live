"""Load simulator: N moving riders, M orders arriving over time. Checks for double assignment
and over-capacity while it runs.

  python scripts/simulate.py https://your-app.onrender.com --orders 200 --riders 100 --duration 120
Riders ping every --ping seconds (5 in production) and move --step degrees per ping (a simulated speed)."""
import argparse, os, random, sys, threading, time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tests"))
from helpers import Api

ap = argparse.ArgumentParser()
ap.add_argument("base", nargs="?", default="http://localhost:8000")
ap.add_argument("--orders", type=int, default=200)
ap.add_argument("--riders", type=int, default=100)
ap.add_argument("--duration", type=float, default=120, help="seconds over which orders arrive")
ap.add_argument("--ping", type=float, default=5, help="seconds between rider location pings")
ap.add_argument("--step", type=float, default=0.004, help="degrees a rider moves per ping")
ap.add_argument("--capacity", type=int, default=2)
args = ap.parse_args()

CENTER = (22.40, 78.48)  # its own corner of the map
api, lock, stop = Api(args.base), threading.Lock(), threading.Event()
assigned_by, ready_at, latencies, delivered, conflicts = {}, {}, [], set(), []
max_carry = 0
created = 0

actors = api.actors(riders=args.riders, restaurants=10, customers=20, capacity=args.capacity, near=CENTER)
print(f"{len(actors['riders'])} riders, {len(actors['restaurants'])} restaurants, {len(actors['customers'])} customers ready")


def move(lat, lng, target):
    dlat, dlng = target[0] - lat, target[1] - lng
    dist = (dlat ** 2 + dlng ** 2) ** 0.5
    if dist <= args.step:
        return target[0], target[1], True
    return lat + dlat / dist * args.step, lng + dlng / dist * args.step, False


def rider_loop(r):
    global max_carry
    lat, lng = CENTER[0] + random.uniform(-0.03, 0.03), CENTER[1] + random.uniform(-0.03, 0.03)
    jobs = []
    while not stop.is_set():
        try:
            api.ping(r, lat, lng)
            for offer in api.offers(r):
                status, body = api.accept(r, offer["offer_id"])
                if status == 200:
                    oid = body["order_id"]
                    with lock:
                        if assigned_by.setdefault(oid, r["id"]) != r["id"]:
                            conflicts.append(f"order {oid} accepted by two riders")
                        if oid in ready_at:
                            latencies.append(time.time() - ready_at[oid])
                    d = body["order"]["delivery"]
                    jobs.append({"id": oid, "dest": (d["lat"], d["lng"]), "stage": "pickup"})
            with lock:
                max_carry = max(max_carry, len(jobs))
            if len(jobs) > args.capacity:
                conflicts.append(f"rider {r['id']} carries {len(jobs)} orders")
            if jobs:
                job = jobs[0]
                lat, lng, arrived = move(lat, lng, CENTER if job["stage"] == "pickup" else job["dest"])
                if arrived and job["stage"] == "pickup":
                    api.call("POST", f"/api/orders/{job['id']}/status", {"status": "PICKED_UP"}, r["token"])
                    job["stage"] = "deliver"
                elif arrived:
                    api.call("POST", f"/api/orders/{job['id']}/status", {"status": "DELIVERED"}, r["token"])
                    with lock:
                        delivered.add(job["id"])
                    jobs.pop(0)
        except Exception as e:  # a failed request should not kill a rider
            print("rider error:", e)
        time.sleep(args.ping)


def place_order(i):
    global created
    time.sleep(max(0, started + i * args.duration / args.orders - time.time()))  # arrive on schedule
    cust, rest = random.choice(actors["customers"]), random.choice(actors["restaurants"])
    s, o = api.call("POST", "/api/orders", {"restaurant_id": rest["id"], "total": random.randint(100, 900),
                    "lat": CENTER[0] + random.uniform(-0.02, 0.02), "lng": CENTER[1] + random.uniform(-0.02, 0.02)},
                    cust["token"])
    if s != 201:
        print("order failed:", s, o)
        return
    api.pay(o)
    time.sleep(random.uniform(1, 3))  # the kitchen cooks
    with lock:
        ready_at[o["id"]] = time.time()
        created += 1
    api.call("POST", f"/api/orders/{o['id']}/status", {"status": "READY"}, rest["token"])


started = time.time()
riders = [threading.Thread(target=rider_loop, args=(r,), daemon=True) for r in actors["riders"]]
[t.start() for t in riders]
with ThreadPoolExecutor(64) as ex:
    futures = [ex.submit(place_order, i) for i in range(args.orders)]
    last_report = 0
    while time.time() - started < args.duration + 300:
        time.sleep(2)
        if time.time() - last_report > 10:
            last_report = time.time()
            print(f"  t={time.time()-started:5.0f}s  ready={created:3d}  assigned={len(assigned_by):3d}  delivered={len(delivered):3d}")
        if len(delivered) >= args.orders:
            break
stop.set()

latencies.sort()
pct = lambda p: latencies[min(len(latencies) - 1, int(len(latencies) * p))] if latencies else float("nan")
print("\n--- result ---")
print(f"orders created {created}/{args.orders}, assigned {len(assigned_by)}, delivered {len(delivered)}")
print(f"most orders any rider carried at once: {max_carry} (capacity {args.capacity})")
print(f"READY -> rider accepted: median {pct(0.5):.1f}s, 95th percentile {pct(0.95):.1f}s")
print(f"double assignments / capacity breaches: {len(conflicts)}")
for c in conflicts[:5]:
    print("  ", c)
ok = not conflicts and len(delivered) == args.orders and max_carry <= args.capacity
print("SIMULATION OK" if ok else "SIMULATION FAILED")
sys.exit(0 if ok else 1)
