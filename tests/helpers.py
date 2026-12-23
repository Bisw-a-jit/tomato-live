import hashlib, hmac, json, time, urllib.error, urllib.request, uuid


class Api:
    def __init__(self, base, secret="whsec_aiopen_r2_test"):
        self.base, self.secret = base, secret
        self.created = []  # (order_id, restaurant_token) so tests can tidy up

    def call(self, method, path, body=None, token=None, headers=None, raw=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        h = {"content-type": "application/json", **(headers or {})}
        if token:
            h["authorization"] = "Bearer " + token
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"null")

    def sign(self, raw, t=None):
        t = int(time.time()) if t is None else t
        return f"t={t},v1=" + hmac.new(self.secret.encode(), f"{t}.".encode() + raw, hashlib.sha256).hexdigest()

    def pay(self, order):
        event = {"id": "evt_" + uuid.uuid4().hex, "type": "payment.succeeded",
                 "data": {"order_id": order["id"], "amount": order["total"]}}
        raw = json.dumps(event).encode()
        return self.call("POST", "/api/payments/webhook", raw=raw, headers={"X-Signature": self.sign(raw)})

    def actors(self, riders=0, restaurants=1, customers=1, capacity=2, near=(17.40, 78.48)):
        _, a = self.call("POST", "/api/eval/actors", {"riders": riders, "restaurants": restaurants,
                         "customers": customers, "near": {"lat": near[0], "lng": near[1]},
                         "rider_capacity": capacity})
        return a

    def ready_order(self, cust, rest, total=250):
        _, o = self.call("POST", "/api/orders", {"restaurant_id": rest["id"], "total": total}, cust["token"])
        self.pay(o)
        s, _ = self.call("POST", f"/api/orders/{o['id']}/status", {"status": "READY"}, rest["token"])
        assert s == 200, "could not mark order READY"
        self.created.append((o["id"], rest["token"]))
        return o["id"]

    def cleanup(self):
        """Cancel whatever this test run left open, so it cannot be offered to anyone else's riders."""
        for oid, token in self.created:
            self.call("POST", f"/api/orders/{oid}/status", {"status": "CANCELLED"}, token)

    def ping(self, rider, lat, lng):
        return self.call("POST", f"/api/riders/{rider['id']}/location", {"lat": lat, "lng": lng}, rider["token"])

    def offers(self, rider):
        return self.call("GET", f"/api/riders/{rider['id']}/offers", token=rider["token"])[1]["offers"]

    def accept(self, rider, offer_id):
        return self.call("POST", f"/api/riders/{rider['id']}/offers/{offer_id}/accept", token=rider["token"])

    def order(self, cust, order_id):
        return self.call("GET", f"/api/orders/{order_id}", token=cust["token"])[1]


def wait_for(fn, timeout=15, every=0.25):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(every)
    return None
