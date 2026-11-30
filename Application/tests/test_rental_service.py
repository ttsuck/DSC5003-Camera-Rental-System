"""Run with python -m unittest discover -s tests -p test_rental_service.py -v."""
import shutil
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

from src import rental_service as s

ROOT = Path(__file__).resolve().parents[1]
START = "2026-11-12 10:00:00"
DUE = "2026-11-14 10:00:00"


class RentalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "test.db"
        shutil.copyfile(ROOT / "data/camera_rental_imported.db", self.db)
        with s.session(self.db, True) as c:
            for unit in ["TEST-1", "TEST-2"]:
                c.execute("""INSERT INTO camera_units(asset_unit_id,model_id,serial_no)
                    VALUES(?,'CM011',?)""", (unit, unit))

    def book(self, units=None, start=START, due=DUE):
        return s.create_order(self.db,"U00001",units or ["TEST-1"],start,due,booked_at=start)["order_id"]

    def active(self):
        order = self.book()
        s.checkout_order(self.db,order,START)
        return order

    def sql(self, query, args=()):
        with s.session(self.db) as c:
            return [tuple(row) for row in c.execute(query,args)]

    def test_multicamera_matches_view_and_snapshots(self):
        order = self.book(["TEST-1","TEST-2"])
        self.assertEqual(self.sql("SELECT sum(required_deposit) FROM v_deposit_quote WHERE order_id=?",(order,)),[(3600,)])
        self.assertEqual(self.sql("SELECT base_deposit,held_amount FROM deposit_holds WHERE order_id=?",(order,)),[(5600,3600)])
        self.assertEqual(self.sql("SELECT total_rental_amount FROM rental_orders WHERE order_id=?",(order,)),[(680,)])
        with s.session(self.db,True) as c:
            c.execute("UPDATE camera_models SET daily_rate=1 WHERE model_id='CM011'")
        self.assertEqual(self.sql("SELECT DISTINCT daily_rate,line_total FROM rental_order_items WHERE order_id=?",(order,)),[(170,340)])

    def test_intervals_and_maintenance(self):
        self.book()
        with self.assertRaises(s.BusinessError):
            self.book()
        self.book(start=DUE,due="2026-11-15 10:00:00")
        with s.session(self.db,True) as c:
            c.execute("""INSERT INTO maintenance_records(maintenance_id,asset_unit_id,start_at,end_at)
                VALUES('TEST-M','TEST-2',?,?)""",(START,DUE))
        with self.assertRaises(s.BusinessError):
            self.book(["TEST-2"])

    def test_concurrent_double_booking(self):
        barrier = Barrier(2)
        def worker(_):
            barrier.wait()
            try:
                self.book()
                return "booked"
            except s.BusinessError:
                return "blocked"
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(worker,range(2)),["booked","blocked"])

    def test_checkout_and_clean_return_once(self):
        order = self.active()
        with self.assertRaises(s.BusinessError):
            s.checkout_order(self.db,order,START)
        result = s.return_order(self.db,order,DUE,98)
        self.assertEqual((result["released"],result["captured"],result["late_days"]),(1800,0,0))
        with self.assertRaises(s.BusinessError):
            s.return_order(self.db,order,DUE,98)
        self.assertEqual(self.sql("SELECT status FROM camera_units WHERE asset_unit_id='TEST-1'"),[("AVAILABLE",)])
        self.assertEqual(self.sql("SELECT count(*) FROM inspection_records WHERE order_id=?",(order,)),[(2,)])

    def test_late_damage_and_outstanding(self):
        order = self.active()
        before = self.sql("SELECT outstanding_amount FROM credit_accounts WHERE user_id='U00001'")[0][0]
        result = s.return_order(self.db,order,"2026-11-14 10:00:01",60,2000,
                                damaged_unit_ids=["TEST-1"],notes="Cracked screen")
        self.assertEqual(result["late_fee"],s.money("59.50"))
        self.assertEqual((result["captured"],result["released"],result["outstanding_added"]),(1800,0,s.money("259.50")))
        self.assertEqual(result["status"],"DAMAGE_CLAIM_OPEN")
        self.assertEqual(self.sql("SELECT status FROM camera_units WHERE asset_unit_id='TEST-1'"),[("MAINTENANCE",)])
        self.assertEqual(self.sql("SELECT outstanding_amount FROM credit_accounts WHERE user_id='U00001'")[0][0],before+259.50)
        self.assertEqual(self.sql("SELECT amount FROM ledger_entries WHERE order_id=? AND entry_type='DAMAGE_CAPTURE'",(order,)),[(1740.5,)])

    def test_overdue_report_matches_settlement(self):
        # Use different rental dates so the same test camera can be booked again.
        from datetime import datetime, timedelta
        for week, (seconds, expected_days) in enumerate([
            (0, 0), (3600, 1), (86400, 1), (86401, 2)
        ]):
            with self.subTest(seconds=seconds):
                start = datetime(2027, 1, 1, 14) + timedelta(weeks=week)
                due = start + timedelta(days=1)
                returned = due + timedelta(seconds=seconds)
                oid = self.book(start=str(start), due=str(due))
                s.checkout_order(self.db, oid, str(start))
                result = s.return_order(self.db, oid, str(returned), 95)
                fee = s.money("59.50") * expected_days
                self.assertEqual((result["late_days"], result["late_fee"]), (expected_days, fee))
                rows = self.sql("SELECT overdue_days,late_fee FROM v_overdue_orders WHERE order_id=?", (oid,))
                self.assertEqual(rows, [(expected_days, fee)] if expected_days else [])

    def test_legacy_released_deposit_is_not_settled_twice(self):
        oid = "ORD000007"
        before = self.sql("SELECT * FROM deposit_holds WHERE order_id=?", (oid,))
        ledger = self.sql("SELECT * FROM ledger_entries WHERE order_id=?", (oid,))
        checks = self.sql("SELECT * FROM inspection_records WHERE order_id=?", (oid,))
        with self.assertRaisesRegex(s.BusinessError, "Deposit"):
            s.return_order(self.db, oid, "2027-01-01 14:00:00", 90)
        self.assertEqual(before, self.sql("SELECT * FROM deposit_holds WHERE order_id=?", (oid,)))
        self.assertEqual(ledger, self.sql("SELECT * FROM ledger_entries WHERE order_id=?", (oid,)))
        self.assertEqual(checks, self.sql("SELECT * FROM inspection_records WHERE order_id=?", (oid,)))

    def test_partial_capture(self):
        order = self.active()
        result = s.return_order(self.db,order,DUE,85,"25.25",damaged_unit_ids=["TEST-1"])
        self.assertEqual(result["released"],s.money("1774.75"))
        self.assertEqual(result["status"],"COMPLETED")
        self.assertEqual(self.sql("SELECT status FROM damage_claims WHERE order_id=?",(order,)),[("SETTLED",)])

    def test_invalid_inputs(self):
        for units in [[],["TEST-1","TEST-1"],["unknown"]]:
            with self.assertRaises(s.BusinessError):
                s.quote_deposit(self.db,"U00001",units)
        with self.assertRaises(s.BusinessError):
            self.book(start=DUE,due=START)
        order = self.active()
        for damage in [-1,"NaN","Infinity","abc"]:
            with self.assertRaises(s.BusinessError):
                s.return_order(self.db,order,DUE,90,damage)
        for args in [(101,0), (90,25)]:
            with self.assertRaises(s.BusinessError):
                s.return_order(self.db,order,DUE,*args)
        self.assertEqual(self.sql("SELECT status FROM rental_orders WHERE order_id=?",(order,)),[("ACTIVE",)])

    def test_credit_boundaries_and_ambiguous_rule(self):
        for score,expected in [(300,2800),(649,2800),(650,1800),(699,1800),(700,1120),
                               (749,1120),(750,560),(799,560),(800,280),(850,280)]:
            with s.session(self.db,True) as c:
                c.execute("UPDATE credit_accounts SET credit_score=? WHERE user_id='U00001'",(score,))
            self.assertEqual(s.quote_deposit(self.db,"U00001",["TEST-1"])["held_amount"],expected)
        with s.session(self.db,True) as c:
            c.execute("INSERT INTO credit_rules VALUES('BAD',800,850,0,0,'Overlap')")
        with self.assertRaises(s.BusinessError):
            self.book()

    def test_checkout_delayed_by_unreturned_loan(self):
        first = self.book()
        second = self.book(start=DUE,due="2026-11-16 10:00:00")
        s.checkout_order(self.db,first,START)
        with self.assertRaises(s.BusinessError):
            s.checkout_order(self.db,second,DUE)
        s.return_order(self.db,first,DUE,95)
        s.checkout_order(self.db,second,DUE)

    def test_booking_rolls_back_after_ledger_failure(self):
        tables = ["rental_orders","rental_order_items","deposit_holds","ledger_entries"]
        before = [self.sql("SELECT count(*) FROM "+t) for t in tables]
        with s.session(self.db,True) as c:
            c.execute("""CREATE TRIGGER fail_insert BEFORE INSERT ON ledger_entries
                BEGIN SELECT RAISE(ABORT,'forced booking failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.book()
        self.assertEqual(before,[self.sql("SELECT count(*) FROM "+t) for t in tables])

    def test_return_rolls_back_after_claim_and_inspection(self):
        order = self.active()
        with s.session(self.db,True) as c:
            c.execute("""CREATE TRIGGER fail_return BEFORE UPDATE ON rental_orders
                BEGIN SELECT RAISE(ABORT,'forced return failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            s.return_order(self.db,order,DUE,60,25,damaged_unit_ids=["TEST-1"])
        self.assertEqual(self.sql("SELECT status FROM deposit_holds WHERE order_id=?",(order,)),[("HELD",)])
        self.assertEqual(self.sql("SELECT count(*) FROM damage_claims WHERE order_id=?",(order,)),[(0,)])
        self.assertEqual(self.sql("SELECT entry_type FROM ledger_entries WHERE order_id=?",(order,)),[("DEPOSIT_HOLD",)])
        self.assertEqual(self.sql("SELECT inspection_type FROM inspection_records WHERE order_id=?",(order,)),[("CHECKOUT",)])
        self.assertEqual(self.sql("PRAGMA foreign_key_check"),[])

