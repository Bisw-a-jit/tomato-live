"""Live tracking checks.  python tests/day4_check.py [base_url]"""
import json, sys, threading, time, urllib.request
from helpers import Api, wait_for

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
api, failures = Api(BASE), 0
LAT, LNG = 21.40, 78.48  # its own corner of the map


def check(name, ok, got=""):
    global failures
    failures += 0 if ok else 1
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else f"   got: {got}"))


class Stream:
    """Reads an SSE stream on a thread and keeps every event."""
    def __init__(self, path, token):
        self.events, self.closed = [], False
        req = urllib.request.Request(BASE + path, headers={"authorization": "Bearer " + token})
        self.resp = urllib.request.urlopen(req, timeout=90)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        name = None
        try:
            for raw in self.resp:
                line = raw.decode().rstrip("\n")
                if line.startswith("event:"):
                    name = line[6:].strip()
                elif line.startswith("data:"):
                    self.events.append((name, json.loads(line[5:])))
        except Exception:
            pass
        self.closed = True

    def last(self):
        return self.events[-1][1] if self.events else None


a = api.actors(riders=1, capacity=2, near=(LAT, LNG))
cust, rest, rider = a["customers"][0], a["restaurants"][0], a["riders"][0]
stranger = api.actors(customers=1, restaurants=0, near=(LAT, LNG))["customers"][0]

dest_lat = LAT + 0.02  # about 2.2 km from the restaurant
s, o = api.call("POST", "/api/orders", {"restaurant_id": rest["id"], "total": 300, "lat": dest_lat, "lng": LNG}, cust["token"])
oid = o["id"]
stream = Stream(f"/api/orders/{oid}/track", cust["token"])
first = wait_for(lambda: stream.events, 10)
check("first event is a snapshot with status PLACED", first and first[0][0] == "snapshot" and first[0][1]["status"] == "PLACED", first)
check("snapshot already carries an ETA", first[0][1]["eta_minutes"] is not None, first)

s, e = api.call("GET", f"/api/orders/{oid}/track", token=stranger["token"])
check("another customer cannot subscribe -> 403", s == 403, (s, e))
q = urllib.request.urlopen(f"{BASE}/api/orders/{oid}/track?token={cust['token']}", timeout=20)
check("?token= works for browsers (EventSource)", q.status == 200 and q.headers["content-type"].startswith("text/event-stream"))
q.close()

api.pay(o)
check("payment shows up on the stream as ACCEPTED", wait_for(lambda: stream.last()["status"] == "ACCEPTED", 10))
api.call("POST", f"/api/orders/{oid}/status", {"status": "READY"}, rest["token"])
check("READY shows up on the stream", wait_for(lambda: stream.last()["status"] == "READY", 10))

api.ping(rider, LAT - 0.03, LNG)  # rider starts about 3.3 km behind the restaurant
offer = wait_for(lambda: api.offers(rider), 15)
api.accept(rider, offer[0]["offer_id"])
assigned = wait_for(lambda: stream.last()["rider"], 10)
check("stream shows the assigned rider", bool(assigned) and assigned["id"] == rider["id"], stream.last())

api.ping(rider, LAT - 0.03, LNG); time.sleep(1)
eta_far = stream.last()["eta_seconds"]
api.ping(rider, LAT - 0.01, LNG); time.sleep(1)
eta_mid = stream.last()["eta_seconds"]
check("rider position arrives live", stream.last()["rider"]["lat"] == LAT - 0.01, stream.last())
check("ETA shrinks as the rider approaches", eta_mid < eta_far, (eta_far, eta_mid))
check("ETA is sensible (between 5 and 60 minutes)", 300 <= eta_far <= 3600, eta_far)

api.ping(rider, LAT, LNG)
api.call("POST", f"/api/orders/{oid}/status", {"status": "PICKED_UP"}, rider["token"])
check("PICKED_UP shows up on the stream", wait_for(lambda: stream.last()["status"] == "PICKED_UP", 10))
api.ping(rider, LAT + 0.01, LNG); time.sleep(1)
eta_pick = stream.last()["eta_seconds"]
api.ping(rider, LAT + 0.019, LNG); time.sleep(1)
eta_near = stream.last()["eta_seconds"]
check("ETA keeps falling on the way to the customer", eta_near < eta_pick, (eta_pick, eta_near))

api.call("POST", f"/api/orders/{oid}/status", {"status": "DELIVERED"}, rider["token"])
check("DELIVERED arrives with ETA 0", wait_for(lambda: stream.last()["status"] == "DELIVERED" and stream.last()["eta_seconds"] == 0, 10), stream.last())
check("stream closes itself once the order is finished", wait_for(lambda: stream.closed, 10))

print("\nALL PASSED" if not failures else f"\n{failures} FAILED")
sys.exit(1 if failures else 0)
