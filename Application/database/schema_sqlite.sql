-- SQLite schema converted from uploaded MySQL schema. Re-running resets tables.
PRAGMA foreign_keys = ON;
DROP VIEW IF EXISTS v_deposit_quote;
DROP VIEW IF EXISTS v_overdue_orders;




DROP TABLE IF EXISTS credit_events;
DROP TABLE IF EXISTS maintenance_records;
DROP TABLE IF EXISTS ledger_entries;
DROP TABLE IF EXISTS damage_claims;
DROP TABLE IF EXISTS inspection_records;
DROP TABLE IF EXISTS deposit_holds;
DROP TABLE IF EXISTS rental_order_items;
DROP TABLE IF EXISTS rental_orders;
DROP TABLE IF EXISTS camera_units;
DROP TABLE IF EXISTS camera_models;
DROP TABLE IF EXISTS credit_rules;
DROP TABLE IF EXISTS credit_accounts;
DROP TABLE IF EXISTS users;



CREATE TABLE users (
  user_id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  email TEXT NOT NULL UNIQUE,
  phone TEXT,
  role TEXT NOT NULL DEFAULT 'CUSTOMER' CHECK (role IN ('CUSTOMER','STAFF','ADMIN')),
  status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE','SUSPENDED','INACTIVE')),
  created_at TEXT NOT NULL
);

CREATE TABLE credit_accounts (
  credit_account_id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL UNIQUE,
  credit_score INTEGER NOT NULL,
  outstanding_amount NUMERIC NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL,
  CONSTRAINT fk_credit_user FOREIGN KEY(user_id) REFERENCES users(user_id),
  CONSTRAINT chk_credit_score CHECK (credit_score BETWEEN 300 AND 850),
  CONSTRAINT chk_outstanding CHECK (outstanding_amount >= 0)
);

CREATE TABLE credit_rules (
  rule_id TEXT PRIMARY KEY,
  min_score INTEGER NOT NULL,
  max_score INTEGER NOT NULL,
  exemption_rate NUMERIC NOT NULL,
  exemption_cap NUMERIC NOT NULL,
  rule_name TEXT NOT NULL,
  CONSTRAINT chk_rule_score CHECK (min_score <= max_score),
  CONSTRAINT chk_exemption_rate CHECK (exemption_rate BETWEEN 0 AND 1),
  CONSTRAINT chk_exemption_cap CHECK (exemption_cap >= 0)
);

CREATE TABLE camera_models (
  model_id TEXT PRIMARY KEY,
  brand TEXT NOT NULL,
  model_name TEXT NOT NULL,
  category TEXT NOT NULL,
  daily_rate NUMERIC NOT NULL,
  base_deposit NUMERIC NOT NULL,
  replacement_value NUMERIC NOT NULL,
  CONSTRAINT uq_model UNIQUE(brand, model_name),
  CONSTRAINT chk_model_money CHECK (daily_rate >= 0 AND base_deposit >= 0 AND replacement_value >= 0)
);

CREATE TABLE camera_units (
  asset_unit_id TEXT PRIMARY KEY,
  model_id TEXT NOT NULL,
  serial_no TEXT NOT NULL UNIQUE,
  condition TEXT NOT NULL DEFAULT 'GOOD' CHECK (condition IN ('EXCELLENT','GOOD','FAIR','POOR')),
  status TEXT NOT NULL DEFAULT 'AVAILABLE' CHECK (status IN ('AVAILABLE','RENTED','MAINTENANCE','RETIRED','LOST')),
  purchase_date TEXT,
  CONSTRAINT fk_unit_model FOREIGN KEY(model_id) REFERENCES camera_models(model_id)
);

CREATE TABLE rental_orders (
  order_id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  start_at TEXT NOT NULL,
  due_at TEXT NOT NULL,
  actual_return_at TEXT NULL,
  status TEXT NOT NULL CHECK (status IN ('DRAFT','PENDING_DEPOSIT','CONFIRMED','ACTIVE','RETURN_PENDING_INSPECTION',
              'COMPLETED','OVERDUE','CANCELLED','DAMAGE_CLAIM_OPEN')),
  total_rental_amount NUMERIC NOT NULL DEFAULT 0,
  late_fee NUMERIC NOT NULL DEFAULT 0,
  damage_amount NUMERIC NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  CONSTRAINT fk_order_user FOREIGN KEY(user_id) REFERENCES users(user_id),
  CONSTRAINT chk_order_dates CHECK (start_at < due_at),
  CONSTRAINT chk_order_money CHECK (total_rental_amount >= 0 AND late_fee >= 0 AND damage_amount >= 0)
);

CREATE TABLE rental_order_items (
  order_item_id TEXT PRIMARY KEY,
  order_id TEXT NOT NULL,
  asset_unit_id TEXT NOT NULL,
  daily_rate NUMERIC NOT NULL,
  rental_days INTEGER NOT NULL,
  line_total NUMERIC NOT NULL,
  CONSTRAINT fk_item_order FOREIGN KEY(order_id) REFERENCES rental_orders(order_id),
  CONSTRAINT fk_item_unit FOREIGN KEY(asset_unit_id) REFERENCES camera_units(asset_unit_id),
  CONSTRAINT chk_item_days CHECK (rental_days > 0),
  CONSTRAINT chk_item_money CHECK (daily_rate >= 0 AND line_total >= 0)
);

CREATE TABLE deposit_holds (
  deposit_hold_id TEXT PRIMARY KEY,
  order_id TEXT NOT NULL UNIQUE,
  user_id TEXT NOT NULL,
  base_deposit NUMERIC NOT NULL,
  held_amount NUMERIC NOT NULL,
  released_amount NUMERIC NOT NULL DEFAULT 0,
  captured_amount NUMERIC NOT NULL DEFAULT 0,
  status TEXT NOT NULL CHECK (status IN ('PENDING','HELD','RELEASED','PARTIALLY_CAPTURED','SETTLED','FULLY_CAPTURED')),
  held_at TEXT NOT NULL,
  released_at TEXT NULL,
  CONSTRAINT fk_deposit_order FOREIGN KEY(order_id) REFERENCES rental_orders(order_id),
  CONSTRAINT fk_deposit_user FOREIGN KEY(user_id) REFERENCES users(user_id),
  CONSTRAINT chk_deposit_money CHECK (
    base_deposit >= 0 AND held_amount >= 0 AND released_amount >= 0 AND captured_amount >= 0
    AND released_amount + captured_amount <= held_amount
  )
);

CREATE TABLE inspection_records (
  inspection_id TEXT PRIMARY KEY,
  order_id TEXT NOT NULL,
  inspection_type TEXT NOT NULL CHECK (inspection_type IN ('CHECKOUT','RETURN')),
  inspected_at TEXT NOT NULL,
  condition_score INTEGER NOT NULL,
  damage_amount NUMERIC NOT NULL DEFAULT 0,
  notes TEXT,
  CONSTRAINT fk_inspection_order FOREIGN KEY(order_id) REFERENCES rental_orders(order_id),
  CONSTRAINT chk_condition_score CHECK (condition_score BETWEEN 0 AND 100),
  CONSTRAINT chk_inspection_damage CHECK (damage_amount >= 0)
);

CREATE TABLE damage_claims (
  claim_id TEXT PRIMARY KEY,
  order_id TEXT NOT NULL,
  assessed_amount NUMERIC NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('OPEN','SETTLED','REJECTED')),
  description TEXT,
  assessed_at TEXT NOT NULL,
  CONSTRAINT fk_claim_order FOREIGN KEY(order_id) REFERENCES rental_orders(order_id),
  CONSTRAINT chk_claim_amount CHECK (assessed_amount >= 0)
);

CREATE TABLE ledger_entries (
  ledger_id TEXT PRIMARY KEY,
  order_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  entry_type TEXT NOT NULL CHECK (entry_type IN ('DEPOSIT_HOLD','DEPOSIT_RELEASE','LATE_FEE','DAMAGE_CAPTURE','REFUND')),
  amount NUMERIC NOT NULL,
  created_at TEXT NOT NULL,
  description TEXT,
  CONSTRAINT fk_ledger_order FOREIGN KEY(order_id) REFERENCES rental_orders(order_id),
  CONSTRAINT fk_ledger_user FOREIGN KEY(user_id) REFERENCES users(user_id),
  CONSTRAINT chk_ledger_amount CHECK (amount >= 0)
);

CREATE TABLE maintenance_records (
  maintenance_id TEXT PRIMARY KEY,
  asset_unit_id TEXT NOT NULL,
  start_at TEXT NOT NULL,
  end_at TEXT NOT NULL,
  cost NUMERIC NOT NULL DEFAULT 0,
  reason TEXT,
  CONSTRAINT fk_maintenance_unit FOREIGN KEY(asset_unit_id) REFERENCES camera_units(asset_unit_id),
  CONSTRAINT chk_maintenance_dates CHECK (start_at < end_at),
  CONSTRAINT chk_maintenance_cost CHECK (cost >= 0)
);

CREATE TABLE credit_events (
  credit_event_id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  order_id TEXT NULL,
  event_type TEXT NOT NULL CHECK (event_type IN ('ON_TIME_RETURN','OVERDUE','DAMAGE','OTHER')),
  score_change INTEGER NOT NULL,
  created_at TEXT NOT NULL,
  description TEXT,
  CONSTRAINT fk_event_user FOREIGN KEY(user_id) REFERENCES users(user_id),
  CONSTRAINT fk_event_order FOREIGN KEY(order_id) REFERENCES rental_orders(order_id)
);

CREATE INDEX idx_orders_user_status ON rental_orders(user_id, status);
CREATE INDEX idx_orders_dates ON rental_orders(start_at, due_at);
CREATE INDEX idx_order_items_asset ON rental_order_items(asset_unit_id);
CREATE INDEX idx_ledger_order_created ON ledger_entries(order_id, created_at);
CREATE INDEX idx_maintenance_asset_time ON maintenance_records(asset_unit_id, start_at, end_at);
CREATE INDEX idx_credit_score ON credit_accounts(credit_score);
CREATE INDEX idx_claim_status ON damage_claims(status);

-- Credit-based deposit quotation
CREATE VIEW v_deposit_quote AS
SELECT
    o.order_id,
    o.user_id,
    ca.credit_score,
    cm.model_id,
    cm.model_name,
    cm.base_deposit,
    cr.rule_name,
    cr.exemption_rate,
    cr.exemption_cap,
    MIN(cm.base_deposit * cr.exemption_rate, cr.exemption_cap) AS exemption_amount,
    cm.base_deposit -
      MIN(cm.base_deposit * cr.exemption_rate, cr.exemption_cap) AS required_deposit
FROM rental_orders o
JOIN credit_accounts ca ON ca.user_id = o.user_id
JOIN rental_order_items oi ON oi.order_id = o.order_id
JOIN camera_units cu ON cu.asset_unit_id = oi.asset_unit_id
JOIN camera_models cm ON cm.model_id = cu.model_id
JOIN credit_rules cr ON ca.credit_score BETWEEN cr.min_score AND cr.max_score;

-- Overdue calculation example view
CREATE VIEW v_overdue_orders AS
WITH timing AS (
    SELECT order_id, user_id, due_at, actual_return_at, late_fee,
           CAST(strftime('%s', COALESCE(actual_return_at, datetime('now','+8 hours'))) AS INTEGER)
           - CAST(strftime('%s', due_at) AS INTEGER) AS seconds_late
    FROM rental_orders
    WHERE actual_return_at IS NOT NULL
       OR status IN ('ACTIVE', 'OVERDUE', 'RETURN_PENDING_INSPECTION')
)
SELECT order_id, user_id, due_at, actual_return_at,
       (seconds_late + 86399) / 86400 AS overdue_days, late_fee
FROM timing
WHERE seconds_late > 0;
