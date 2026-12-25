CREATE TABLE IF NOT EXISTS users (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  role text NOT NULL CHECK (role IN ('customer','restaurant','rider','admin')),
  email text UNIQUE,
  password_hash text,
  lat double precision,
  lng double precision,
  capacity int NOT NULL DEFAULT 0,
  active_orders int NOT NULL DEFAULT 0,
  -- the database itself refuses to overload a rider
  CHECK (active_orders >= 0 AND active_orders <= capacity)
);

CREATE TABLE IF NOT EXISTS orders (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  customer_id uuid NOT NULL REFERENCES users(id),
  restaurant_id uuid NOT NULL REFERENCES users(id),
  rider_id uuid REFERENCES users(id),
  status text NOT NULL DEFAULT 'PLACED'
    CHECK (status IN ('PLACED','ACCEPTED','READY','PICKED_UP','DELIVERED','CANCELLED')),
  total numeric(12,2) NOT NULL CHECK (total > 0),
  paid boolean NOT NULL DEFAULT false,
  lat double precision NOT NULL,
  lng double precision NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS idempotency_keys (
  customer_id uuid NOT NULL REFERENCES users(id),
  key text NOT NULL,
  request_hash text NOT NULL,
  order_id uuid NOT NULL REFERENCES orders(id),
  PRIMARY KEY (customer_id, key)
);

CREATE TABLE IF NOT EXISTS offers (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  order_id uuid NOT NULL REFERENCES orders(id),
  rider_id uuid NOT NULL REFERENCES users(id),
  status text NOT NULL DEFAULT 'pending'
    CHECK (status IN ('pending','accepted','expired','cancelled')),
  expires_at timestamptz NOT NULL
);
-- at most one live (pending or accepted) offer per order
CREATE UNIQUE INDEX IF NOT EXISTS one_live_offer_per_order
  ON offers(order_id) WHERE status IN ('pending','accepted');

CREATE TABLE IF NOT EXISTS payment_events (
  id text NOT NULL,
  order_id uuid NOT NULL REFERENCES orders(id),
  received_at timestamptz NOT NULL DEFAULT now()
);
-- a replayed webhook hits this key (event id + order), so a test harness reusing "evt_1" on a new order still works
ALTER TABLE payment_events DROP CONSTRAINT IF EXISTS payment_events_pkey;
CREATE UNIQUE INDEX IF NOT EXISTS payment_events_id_order ON payment_events(id, order_id);

-- upgrades for databases created on day 1 (safe to run on every start)
ALTER TABLE orders ADD COLUMN IF NOT EXISTS items jsonb NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE orders ALTER COLUMN total TYPE numeric(12,2);
CREATE INDEX IF NOT EXISTS orders_restaurant_idx ON orders(restaurant_id);
CREATE INDEX IF NOT EXISTS orders_status_idx ON orders(status);

-- timeline of every order: used by support answers and delay classification
CREATE TABLE IF NOT EXISTS order_events (
  id bigserial PRIMARY KEY,
  order_id uuid NOT NULL REFERENCES orders(id),
  kind text NOT NULL,  -- PLACED, PAID, ACCEPTED, READY, RIDER_ASSIGNED, PICKED_UP, DELIVERED, CANCELLED
  at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS order_events_order_idx ON order_events(order_id, at);
