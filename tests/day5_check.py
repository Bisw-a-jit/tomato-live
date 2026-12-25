"""Support + ops checks.  python tests/day5_check.py [base_url]"""
import sys
from helpers import Api, wait_for

api, failures = Api(sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"), 0
LAT, LNG = 23.40, 78.48


def check(name, ok, got=""):
    global failures
    failures += 0 if ok else 1
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else f"   got: {got}"))


def ask(who, question, order_id=None):
    body = {"question": question, **({"order_id": order_id} if order_id else {})}
    return api.call("POST", "/api/support/ask", body, who["token"])


a = api.actors(riders=0, restaurants=1, customers=3, near=(LAT, LNG))
a2 = api.actors(riders=0, restaurants=0, customers=0, near=(LAT, LNG))
cust, stranger, newbie = a["customers"]
rest = a["restaurants"][0]
admin = api.call("POST", "/api/eval/actors", {"admins": 1, "near": {"lat": LAT, "lng": LNG}})[1]["admins"][0]

s, o = api.call("POST", "/api/orders", {"restaurant_id": rest["id"], "total": 300}, cust["token"])
oid = o["id"]
s, r = ask(cust, "Where is my order?", oid)
check("PLACED order: answer is grounded (status PLACED, tool was called)",
      s == 200 and r["status"] == "PLACED" and "placed" in r["answer"].lower() and r["tool_calls"], (s, r))
check("response names the mode and the tools used", r["mode"] in ("llm", "rules") and r["tool_calls"][-1]["name"] == "get_order_details", r)

api.pay(o)
s, r = ask(cust, "where is my order?", oid)
check("after payment the answer follows the data (ACCEPTED)", r["status"] == "ACCEPTED", r)
api.call("POST", f"/api/orders/{oid}/status", {"status": "READY"}, rest["token"])
s, r = ask(cust, "Why is my order late?", oid)
check("young order asked 'why is it late' -> not late, no invented reason", r["delay"]["late"] is False and r["status"] == "READY", r)
check("answer does not claim a delay that is not in the data", "late because" not in r["answer"].lower(), r["answer"])

s, r = ask(cust, "Where is my order?")
check("no order id given -> latest order is looked up", r["order_id"] == oid and r["status"] == "READY", r)
check("it used list_my_orders first", [c["name"] for c in r["tool_calls"]][0] == "list_my_orders", r["tool_calls"])
s, r = ask(newbie, "Where is my order?")
check("customer with no orders -> no status invented", s == 200 and r["status"] is None and r["order_id"] is None, (s, r))
s, e = ask(stranger, "Where is my order?", oid)
check("someone else's order -> 403", s == 403, (s, e))
s, e = ask(cust, "Where is my order?", "6b787b8e-feec-47c3-9de0-a05a91484c74")
check("unknown order -> 404", s == 404, (s, e))
s, e = api.call("POST", "/api/support/ask", {"question": ""}, cust["token"])
check("empty question -> 422 in the standard error format", s == 422 and e["error"]["code"] == "VALIDATION_ERROR", (s, e))
s, e = api.call("POST", "/api/support/ask", {"question": "hi"})
check("no token -> 401", s == 401, (s, e))

s, d = api.call("GET", "/api/admin/delays", token=admin["token"])
check("ops endpoint works for admins", s == 200 and {"checked", "late", "by_reason", "orders"} <= set(d), (s, d))
s, e = api.call("GET", "/api/admin/delays", token=cust["token"])
check("ops endpoint refuses customers -> 403", s == 403, (s, e))

mode = ask(cust, "status?", oid)[1]["mode"]
if mode == "rules":  # don't burn model tokens on a flood test
    codes = [ask(newbie, "hello")[0] for _ in range(25)]
    check("flooding the endpoint gets 429", 429 in codes, codes)
api.call("POST", f"/api/orders/{oid}/status", {"status": "CANCELLED"}, rest["token"])
print("\nALL PASSED" if not failures else f"\n{failures} FAILED")
sys.exit(1 if failures else 0)
