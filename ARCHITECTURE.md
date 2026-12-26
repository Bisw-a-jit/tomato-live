# Architecture

One deployable (FastAPI), with Postgres as the source of truth and Redis for fast, disposable state.

```
 customer / restaurant / rider apps
          |  HTTP + SSE
 +--------v---------------------------------------------+
 |  FastAPI app (one process)                            |
 |   auth.py      JWT, roles, register/login             |
 |   orders.py    order API + state machine              |
 |   payments.py  signed webhook                         |
 |   riders.py    location pings, offers, accept         |
 |   tracking.py  SSE stream + ETA                       |
 |   support.py   AI support + delay classifier          |
 |   dispatch.py  queue workers + 1s sweeper (background |
 |                tasks started with the app)            |
 +--------+-----------------------------+----------------+
          |                             |
   Postgres (truth)               Redis (fast, disposable)
   users, orders, offers,         rider GEO set, last-seen,
   order_events, payments,        dispatch queue, pub/sub for
   idempotency keys               tracking, rate limits
```

## Data model
Postgres (created automatically at startup from `app/schema.sql`):

| Table | Key columns | Notes |
|---|---|---|
| `users` | id, role (customer / restaurant / rider / admin), email, password_hash, lat, lng, capacity, active_orders | `CHECK (active_orders BETWEEN 0 AND capacity)`: the database refuses to overload a rider |
| `orders` | id, customer_id, restaurant_id, rider_id (null until accepted), status, total, paid, items (jsonb), lat, lng, created_at, updated_at | status is constrained to the six legal values |
| `order_events` | order_id, kind (PLACED, PAID, ACCEPTED, READY, RIDER_ASSIGNED, PICKED_UP, DELIVERED, CANCELLED), at | timeline used for support answers and delay classification |
| `offers` | id, order_id, rider_id, status (pending / accepted / expired / cancelled), expires_at | unique partial index: one pending-or-accepted offer per order |
| `idempotency_keys` | (customer_id, key), request_hash, order_id | makes `POST /api/orders` safe to repeat |
| `payment_events` | (id, order_id) unique | makes a repeated webhook a no-op |

Redis (disposable; Postgres can rebuild what matters):

| Key | Type | Purpose |
|---|---|---|
| `riders:geo` | GEO set | latest position of every rider |
| `riders:seen` | sorted set (score = last ping time) | offline detection after 60 s |
| `riders:seeded` | set | riders created by the test hook that have not pinged yet (used only as a fallback) |
| `dispatch:queue`, `dispatch:queued` | list, set | orders waiting for dispatch, and a de-duplication set |
| `rider:orders:{rider_id}` | set | orders a rider is carrying, so pings reach the right tracking streams |
| `track:{order_id}` | pub/sub channel | live updates for the tracking stream |
| `rl:*` | counters with expiry | rate limits |

## Order lifecycle
`PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED`, and `CANCELLED` from PLACED, ACCEPTED or READY.
`orders.py` has two tables: `LEGAL` (which moves exist) and `ACTORS` (who may make each move). The order row is
locked with `SELECT ... FOR UPDATE` before any change, so two simultaneous changes cannot both win.
A successful payment webhook marks the order paid and moves it to ACCEPTED; a restaurant cannot accept an
unpaid order. Customers can cancel until the food is ready; riders cannot cancel.

## Idempotency
`Idempotency-Key` + customer id is stored with a hash of the request body. A Postgres advisory lock on that pair
makes parallel duplicates take turns, so the second finds the first one's order and returns it (`200`,
`Idempotent-Replayed: true`). The same key with a different body is `422`.

## Rider locations (M3)
Each ping is two Redis writes: `GEOADD riders:geo` and `ZADD riders:seen <now>`. No SQL. 100 riders pinging every
5 s is about 20 writes/s, far below what one Redis handles. "Nearest rider" is one `GEOSEARCH ... ASC`. A rider
whose last ping is older than 60 s is skipped in every query, and the sweeper removes them from the GEO set.

## Dispatch (M4)
1. Marking an order READY commits, then pushes its id on a Redis list. The HTTP request returns immediately.
2. Four async workers pop ids. A worker takes a per-order advisory lock, finds online riders inside the radius
   (nearest first), keeps those with a free slot (`capacity - active_orders - pending offers > 0`) who were not
   recently offered this order, and inserts one offer that expires in 30 s.
3. A sweeper runs every second: it expires offers past their deadline and re-queues those orders; every 3 s it
   re-queues the 60 oldest READY orders that have no live offer (a batch, so a long waiting list does not burn
   CPU). Riders who really sent a location ping are always tried before riders the test hook placed that never pinged. Postgres is the truth, so a lost queue entry or a restart
   cannot strand an order.

If no rider takes a READY order within 15 minutes (`GIVE_UP_MINUTES`), the sweeper cancels it, so abandoned orders
cannot hold riders or pile up forever.

### How double assignment is prevented (several independent layers)
- A unique partial index allows **one live (pending/accepted) offer per order**.
- Accepting locks the order row, then the offer row, then claims capacity with one statement:
  `UPDATE users SET active_orders = active_orders + 1 WHERE id = $1 AND active_orders < capacity`.
  Only after that succeeds is `orders.rider_id` set. The order must still be READY with no rider.
- A `CHECK (active_orders >= 0 AND active_orders <= capacity)` makes the database itself refuse an overload.
- Locks are always taken in the same order (order, offer, rider), so requests wait but never deadlock.

### Accepting after the timeout
The accept transaction compares `expires_at` with the database clock. If time is up (or the sweeper already
expired the offer) the rider gets `409 OFFER_EXPIRED` and nothing changes; the order has moved to the next rider.
Accepting the same live offer twice is idempotent.

## Live tracking (M5)
Each order has a Redis pub/sub channel. Status changes, assignment and rider pings publish to it (a ping looks up
the rider's current orders in a small Redis set, so it still avoids SQL). `GET /api/orders/{id}/track` subscribes
first, then sends a snapshot, then an update for every event, and closes after DELIVERED/CANCELLED. The ETA is
recomputed on each event from the rider's live position (see README for the formula).

## Payments (M6)
`X-Signature: t=<unix>,v1=<hmac>`. The HMAC-SHA256 covers `"<t>.<raw body>"`. Verified before parsing, compared in
constant time. A correctly signed request older than 5 minutes is rejected (replay). The pair (event id, order id) is
unique in `payment_events`, so a re-delivered event is acknowledged (`duplicate: true`) but has no second effect.
The paid amount must equal the order total.

## AI support (M7)
`POST /api/support/ask` gives Claude two tools, `get_order_details` and `list_my_orders`. Tools run with the caller's
permissions, so the model cannot read someone else's order. The answer is rejected (and replaced by a rule-based
answer built from the same tool data) if the model answered without calling a tool, contradicted the status, or
the API failed. With no API key the rule-based path is used. Delay reasons come from `classify()`, deterministic code
over stage durations (payment, prep, rider search, pickup, transit); `GET /api/admin/delays` gives ops the late
orders with reasons and counts.

## Trade-offs and what I would do next
- One process runs the API and the workers. To scale out: run workers as a separate process (the queue and locks
  already allow several), and keep the rider->orders set in Postgres-backed state so a Redis restart cannot lose it.
- Redis runs inside the container for this deployment, so a restart loses locations until riders ping again (5 s).
- Surge-aware assignment and batching two orders on one route are not built.
- Rate limiting exists for login, register and support only; order and location endpoints are deliberately unlimited
  because riders and test harnesses legitimately send many requests.
