"""SQLite rental workflows. Public functions take an existing database path."""
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
import sqlite3
from uuid import uuid4


class BusinessError(ValueError):
    """A request that the UI can ask the operator to correct."""


CENT = Decimal("0.01")
LATE_RATE = Decimal("0.35")
STAMP = "%Y-%m-%d %H:%M:%S"


def money(value):
    try:
        x = Decimal(str(value))
        if not x.is_finite() or x < 0 or x > 999999999999:
            raise BusinessError("Amount outside supported range")
        return x.quantize(CENT, rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError) as exc:
        raise BusinessError("Invalid amount") from exc


def stamp(value):
    try:
        parsed = datetime.strptime(value, STAMP)
        if parsed.strftime(STAMP) != value:
            raise ValueError
        return parsed
    except (TypeError, ValueError) as exc:
        raise BusinessError("Use YYYY-MM-DD HH:MM:SS") from exc


def days(delta):
    return (delta + timedelta(days=1) - timedelta(seconds=1)) // timedelta(days=1)


def interval(start, due):
    length = stamp(due) - stamp(start)
    if length <= timedelta(0):
        raise BusinessError("Due time must follow start")
    return days(length)


def uid(prefix):
    return prefix + uuid4().hex


@contextmanager
def session(db, write=False):
    mode = "rw" if write else "ro"
    con = sqlite3.connect(Path(db).resolve().as_uri() + "?mode=" + mode,
                          uri=True, isolation_level=None, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA foreign_keys=ON")
        con.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield con
        con.commit()
    except BaseException:
        con.rollback()
        raise
    finally:
        con.close()


# An outstanding physical loan has no guaranteed return date.
STOCK = """
SELECT u.asset_unit_id, m.model_id, m.model_name, m.daily_rate, m.base_deposit
FROM camera_units u JOIN camera_models m USING(model_id)
WHERE u.status='AVAILABLE'
AND NOT EXISTS (SELECT 1 FROM maintenance_records r
    WHERE r.asset_unit_id=u.asset_unit_id AND r.start_at < :due AND r.end_at > :start)
AND NOT EXISTS (SELECT 1 FROM rental_order_items i JOIN rental_orders o USING(order_id)
    WHERE i.asset_unit_id=u.asset_unit_id AND o.order_id <> :skip AND
    ((o.status IN ('ACTIVE','OVERDUE','RETURN_PENDING_INSPECTION') AND o.actual_return_at IS NULL)
     OR (o.status IN ('CONFIRMED','PENDING_DEPOSIT') AND o.start_at < :due AND o.due_at > :start)))
ORDER BY u.asset_unit_id
"""


def stock(con, start, due, skip=""):
    return [dict(r) for r in con.execute(STOCK, dict(start=start, due=due, skip=skip))]


def find_available_units(db, start_at, due_at):
    interval(start_at, due_at)
    with session(db) as con:
        return stock(con, start_at, due_at)


def quote(con, user, units):
    if not isinstance(units, (list, tuple)) or not units or not all(isinstance(i, str) for i in units):
        raise BusinessError("Choose at least one unit")
    if len(set(units)) != len(units):
        raise BusinessError("Duplicate unit")
    rules = con.execute("""SELECT r.* FROM users u JOIN credit_accounts a USING(user_id)
        JOIN credit_rules r ON a.credit_score BETWEEN r.min_score AND r.max_score
        WHERE u.user_id=? AND u.status='ACTIVE' AND u.role='CUSTOMER'""", (user,)).fetchall()
    if len(rules) != 1:
        raise BusinessError("Expected an active customer and exactly one credit rule")
    r = rules[0]
    items = []
    for unit in units:
        row = con.execute("""SELECT m.base_deposit,m.daily_rate FROM camera_units u
            JOIN camera_models m USING(model_id) WHERE u.asset_unit_id=?""", (unit,)).fetchone()
        if row is None:
            raise BusinessError("Unknown camera unit")
        base = money(row["base_deposit"])
        exempt = money(min(base * Decimal(str(r["exemption_rate"])), money(r["exemption_cap"])))
        items.append(dict(asset_unit_id=unit, daily_rate=money(row["daily_rate"]),
                          base_deposit=base, required_deposit=base-exempt))
    return dict(rule=r["rule_name"], items=items,
                base_deposit=sum(i["base_deposit"] for i in items),
                held_amount=sum(i["required_deposit"] for i in items))


def quote_deposit(db, user_id, unit_ids):
    with session(db) as con:
        return quote(con, user_id, unit_ids)


def ledger(con, order, user, kind, amount, at):
    if amount:
        con.execute("""INSERT INTO ledger_entries
            (ledger_id,order_id,user_id,entry_type,amount,created_at)
            VALUES(?,?,?,?,?,?)""", (uid("L"), order, user, kind, str(amount), at))


def require_stock(con, units, start, due, skip=""):
    available = {r["asset_unit_id"] for r in stock(con, start, due, skip)}
    if not available.issuperset(units):
        raise BusinessError("Camera unavailable for the requested period")


def create_order(db, user_id, unit_ids, start_at, due_at, *, booked_at=None):
    n = interval(start_at, due_at)
    at = booked_at or datetime.now().strftime(STAMP)
    if stamp(at) > stamp(start_at):
        raise BusinessError("Booking time is after rental start")
    with session(db, True) as con:
        q = quote(con, user_id, unit_ids)
        require_stock(con, unit_ids, start_at, due_at)
        order = uid("O")
        total = sum(i["daily_rate"] * n for i in q["items"])
        con.execute("""INSERT INTO rental_orders
            (order_id,user_id,start_at,due_at,status,total_rental_amount,created_at)
            VALUES(?,?,?,?,'CONFIRMED',?,?)""", (order,user_id,start_at,due_at,str(total),at))
        for i in q["items"]:
            rate = i["daily_rate"]
            con.execute("""INSERT INTO rental_order_items
                (order_item_id,order_id,asset_unit_id,daily_rate,rental_days,line_total)
                VALUES(?,?,?,?,?,?)""", (uid("I"),order,i["asset_unit_id"],str(rate),n,str(rate*n)))
        con.execute("""INSERT INTO deposit_holds
            (deposit_hold_id,order_id,user_id,base_deposit,held_amount,status,held_at)
            VALUES(?,?,?,?,?,'HELD',?)""", (uid("H"),order,user_id,str(q["base_deposit"]),
                                              str(q["held_amount"]),at))
        ledger(con,order,user_id,"DEPOSIT_HOLD",q["held_amount"],at)
        return dict(order_id=order,status="CONFIRMED",rental_amount=total,held_amount=q["held_amount"])


def checkout_order(db, order_id, checked_out_at, condition_score=100):
    at = stamp(checked_out_at)
    with session(db, True) as con:
        o = con.execute("SELECT * FROM rental_orders WHERE order_id=?", (order_id,)).fetchone()
        if not o or o["status"] != "CONFIRMED" or not stamp(o["start_at"]) <= at < stamp(o["due_at"]):
            raise BusinessError("Checkout requires a confirmed order within its rental period")
        units = [r[0] for r in con.execute("SELECT asset_unit_id FROM rental_order_items WHERE order_id=?", (order_id,))]
        if not units:
            raise BusinessError("No units on order")
        require_stock(con, units, checked_out_at, o["due_at"], order_id)
        inspection(con, order_id, "CHECKOUT", checked_out_at, condition_score, 0, "")
        con.executemany("UPDATE camera_units SET status='RENTED' WHERE asset_unit_id=?", [(u,) for u in units])
        con.execute("UPDATE rental_orders SET status='ACTIVE' WHERE order_id=?", (order_id,))
        return dict(order_id=order_id,status="ACTIVE")


def inspection(con, order, kind, at, score, damage, notes):
    if type(score) != int or not 0 <= score <= 100:
        raise BusinessError("Condition score must be an integer from 0 to 100")
    con.execute("""INSERT INTO inspection_records
        (inspection_id,order_id,inspection_type,inspected_at,condition_score,damage_amount,notes)
        VALUES(?,?,?,?,?,?,?)""", (uid("X"),order,kind,at,score,str(damage),notes))


def return_order(db, order_id, returned_at, condition_score, damage_amount=0, *,
                 damaged_unit_ids=(), notes=""):
    at = stamp(returned_at)
    damage = money(damage_amount)
    with session(db, True) as con:
        o = con.execute("SELECT * FROM rental_orders WHERE order_id=?", (order_id,)).fetchone()
        if not o or o["status"] not in ("ACTIVE","OVERDUE","RETURN_PENDING_INSPECTION") or o["actual_return_at"]:
            raise BusinessError("Order is not awaiting return")
        pickup = con.execute("""SELECT max(inspected_at) FROM inspection_records
            WHERE order_id=? AND inspection_type='CHECKOUT'""", (order_id,)).fetchone()[0]
        if at < stamp(max(o["start_at"], pickup or o["start_at"])):
            raise BusinessError("Return precedes checkout")
        h = con.execute("SELECT * FROM deposit_holds WHERE order_id=?", (order_id,)).fetchone()
        if (not h or h["user_id"] != o["user_id"] or h["status"] != "HELD"
                or h["released_amount"] or h["captured_amount"]):
            raise BusinessError("Deposit is missing, inconsistent or previously settled")
        items = con.execute("SELECT asset_unit_id,daily_rate FROM rental_order_items WHERE order_id=?", (order_id,)).fetchall()
        if not items:
            raise BusinessError("No units on order")
        damaged = set(damaged_unit_ids)
        if bool(damaged) != bool(damage) or not damaged.issubset({i[0] for i in items}):
            raise BusinessError("Identify damaged units on this order for any positive damage charge")
        late_days = max(0, days(at-stamp(o["due_at"])))
        late = money(sum(money(i[1]) for i in items) * LATE_RATE * late_days)
        held = money(h["held_amount"])
        capture = min(held, late+damage)
        release = held-capture
        balance = late+damage-capture
        user = o["user_id"]
        damage_capture = min(damage, max(Decimal(0), held-late))
        open_claim = damage > damage_capture
        status = "DAMAGE_CLAIM_OPEN" if open_claim else "COMPLETED"
        inspection(con, order_id, "RETURN", returned_at, condition_score, damage, notes)
        if damage:
            con.execute("""INSERT INTO damage_claims
                (claim_id,order_id,assessed_amount,status,description,assessed_at) VALUES(?,?,?,?,?,?)""",
                (uid("C"),order_id,str(damage),"OPEN" if open_claim else "SETTLED",notes,returned_at))
        con.execute("""UPDATE deposit_holds SET released_amount=?,captured_amount=?,
            status='SETTLED',released_at=? WHERE order_id=?""", (str(release),str(capture),returned_at,order_id))
        ledger(con,order_id,user,"LATE_FEE",late,returned_at)
        ledger(con,order_id,user,"DAMAGE_CAPTURE",damage_capture,returned_at)
        ledger(con,order_id,user,"DEPOSIT_RELEASE",release,returned_at)
        if balance:
            changed = con.execute("""UPDATE credit_accounts SET outstanding_amount=round(outstanding_amount+?,2),
                updated_at=? WHERE user_id=?""", (str(balance),returned_at,user))
            if not changed.rowcount:
                raise BusinessError("Missing credit account")
        con.execute("""UPDATE rental_orders SET status=?,actual_return_at=?,late_fee=?,damage_amount=?
            WHERE order_id=?""", (status,returned_at,str(late),str(damage),order_id))
        for unit, _ in items:
            if unit in damaged:
                con.execute("UPDATE camera_units SET status='MAINTENANCE' WHERE asset_unit_id=? AND status IN ('RENTED','AVAILABLE')", (unit,))
            else:
                con.execute("""UPDATE camera_units SET status='AVAILABLE' WHERE asset_unit_id=? AND status='RENTED'
                    AND NOT EXISTS (SELECT 1 FROM rental_order_items i JOIN rental_orders o USING(order_id)
                        WHERE i.asset_unit_id=? AND o.actual_return_at IS NULL
                        AND o.status IN ('ACTIVE','OVERDUE','RETURN_PENDING_INSPECTION'))""", (unit,unit))
        return dict(order_id=order_id,status=status,late_days=late_days,late_fee=late,
                    damage=damage,captured=capture,released=release,outstanding_added=balance)
