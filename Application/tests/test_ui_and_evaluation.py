"""DSC5003 Member 4 — Step 3: Interface, Workflow & Evaluation Test Suite.

Run from DSC5003_M4/:
    python3 -m unittest discover -s tests -v

Uses Python's built-in unittest module so it runs in any Python 3.10+ environment
without external packages. All write tests operate on temporary copies of
camera_rental_imported.db and never mutate the source database.
"""

from decimal import Decimal
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from src import analytics  # noqa: E402
from src import rental_service as service  # noqa: E402
import evaluation  # noqa: E402


class BaseM4TestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source_db = evaluation.resolve_db_path()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Path(self._tmp.name) / "working.db"
        shutil.copy2(self.source_db, self.db)

    def tearDown(self):
        self._tmp.cleanup()


class TestCatalogAndSearchQueries(BaseM4TestCase):
    def test_overview_kpis_match_expected_dataset_scale(self):
        kpis = analytics.get_overview_kpis(self.db)
        self.assertEqual(kpis["total_models"], 30)
        self.assertEqual(kpis["total_units"], 200)
        self.assertEqual(kpis["total_orders"], 5000)
        self.assertGreater(kpis["available_units"], 0)
        self.assertGreater(kpis["overdue_orders"], 0)

    def test_catalog_filters_and_search(self):
        all_units = analytics.get_catalog_units(self.db)
        self.assertEqual(len(all_units), 200)

        canon_units = analytics.get_catalog_units(self.db, brand="Canon")
        self.assertGreater(len(canon_units), 0)
        self.assertTrue(all(u["brand"] == "Canon" for u in canon_units))

        avail_units = analytics.get_catalog_units(self.db, status="AVAILABLE")
        self.assertTrue(all(u["status"] == "AVAILABLE" for u in avail_units))

        # Parameterized search should safely handle SQL-like characters
        injected = analytics.get_catalog_units(self.db, search="' OR 1=1 --")
        self.assertEqual(injected, [])

    def test_order_search_and_detail_drilldown(self):
        overdue = analytics.search_orders(self.db, status="OVERDUE", limit=15)
        self.assertEqual(len(overdue), 15)
        self.assertTrue(all(o["status"] == "OVERDUE" for o in overdue))

        sample_id = overdue[0]["order_id"]
        details = analytics.get_order_details(self.db, sample_id)
        self.assertIsNotNone(details)
        self.assertEqual(details["order"]["order_id"], sample_id)
        self.assertGreaterEqual(len(details["items"]), 1)
        self.assertIsNotNone(details["deposit"])


class TestManagementAnalytics(BaseM4TestCase):
    def test_popular_models_ranking_and_totals(self):
        rows = analytics.query_popular_models(self.db, limit=10)
        self.assertEqual(len(rows), 10)
        counts = [r["rental_count"] for r in rows]
        self.assertEqual(counts, sorted(counts, reverse=True))
        self.assertGreater(rows[0]["gross_rental_revenue"], 0)

    def test_overdue_summary_and_orders(self):
        summary = analytics.query_overdue_summary(self.db)
        statuses = {r["status"] for r in summary}
        self.assertIn("OVERDUE", statuses)
        self.assertIn("COMPLETED", statuses)

        top_overdue = analytics.query_overdue_orders(self.db, limit=20)
        self.assertEqual(len(top_overdue), 20)
        days = [r["overdue_days"] for r in top_overdue]
        self.assertEqual(days, sorted(days, reverse=True))

    def test_deposit_stats_by_status_and_credit_tier(self):
        by_status = analytics.query_deposit_by_status(self.db)
        total_holds = sum(r["hold_count"] for r in by_status)
        self.assertEqual(total_holds, 5000)

        by_tier = analytics.query_deposit_by_credit_tier(self.db)
        self.assertEqual(len(by_tier), 5)
        self.assertEqual(sum(r["order_count"] for r in by_tier), 5000)
        # Higher credit tiers should have smaller or equal held ratio vs base deposit
        for row in by_tier:
            self.assertLessEqual(row["avg_held_amount"], row["avg_base_deposit"])


class TestEndToEndUIWorkflows(BaseM4TestCase):
    def test_create_checkout_ontime_return_and_ledger(self):
        customers = analytics.list_active_customers(self.db, limit=10)
        self.assertGreater(len(customers), 0)
        user_id = customers[0]["user_id"]

        start_at = "2026-12-02 10:00:00"
        due_at = "2026-12-05 10:00:00"
        booked_at = "2026-12-01 09:00:00"

        avail = service.find_available_units(self.db, start_at, due_at)
        self.assertGreater(len(avail), 0)
        unit_id = avail[0]["asset_unit_id"]

        quote = service.quote_deposit(self.db, user_id, [unit_id])
        order = service.create_order(self.db, user_id, [unit_id], start_at, due_at, booked_at=booked_at)
        self.assertEqual(order["status"], "CONFIRMED")
        self.assertEqual(order["held_amount"], quote["held_amount"])

        # Double booking the same unit in the same window must fail cleanly
        with self.assertRaises(service.BusinessError):
            service.create_order(self.db, user_id, [unit_id], start_at, due_at, booked_at=booked_at)

        co = service.checkout_order(self.db, order["order_id"], start_at, 98)
        self.assertEqual(co["status"], "ACTIVE")

        ret = service.return_order(self.db, order["order_id"], "2026-12-05 09:00:00", 96, 0, notes="Clean")
        self.assertEqual(ret["status"], "COMPLETED")
        self.assertEqual(ret["late_days"], 0)
        self.assertEqual(ret["late_fee"], Decimal("0.00"))
        self.assertEqual(ret["captured"], Decimal("0.00"))
        self.assertEqual(ret["released"], order["held_amount"])

        details = analytics.get_order_details(self.db, order["order_id"])
        self.assertEqual(details["order"]["status"], "COMPLETED")
        self.assertEqual(details["items"][0]["unit_status"], "AVAILABLE")
        self.assertEqual(len(details["inspections"]), 2)
        with service.session(self.db) as con:
            self.assertEqual(con.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_overdue_damaged_return_and_validation_guards(self):
        user_id = analytics.list_active_customers(self.db, limit=1)[0]["user_id"]
        start_at = "2026-12-02 10:00:00"
        due_at = "2026-12-04 10:00:00"
        unit_id = service.find_available_units(self.db, start_at, due_at)[0]["asset_unit_id"]

        order = service.create_order(
            self.db, user_id, [unit_id], start_at, due_at, booked_at="2026-12-01 10:00:00"
        )
        service.checkout_order(self.db, order["order_id"], start_at, 100)

        # Positive damage without damaged_unit_ids must be rejected without mutating order
        with self.assertRaises(service.BusinessError):
            service.return_order(self.db, order["order_id"], "2026-12-05 10:00:00", 75, 100)
        self.assertEqual(
            analytics.get_order_details(self.db, order["order_id"])["order"]["status"], "ACTIVE"
        )

        # Valid overdue + damaged return settles and moves unit to MAINTENANCE
        ret = service.return_order(
            self.db,
            order["order_id"],
            "2026-12-05 10:00:00",
            75,
            100,
            damaged_unit_ids=[unit_id],
            notes="Scratched mount",
        )
        self.assertEqual(ret["late_days"], 1)
        self.assertGreater(ret["late_fee"], Decimal("0.00"))
        self.assertEqual(ret["damage"], Decimal("100.00"))

        details = analytics.get_order_details(self.db, order["order_id"])
        self.assertEqual(details["items"][0]["unit_status"], "MAINTENANCE")
        self.assertEqual(len(details["claims"]), 1)


class TestEvaluationArtifactsAndPlans(BaseM4TestCase):
    def test_index_benchmark_plans_switch_from_scan_to_search(self):
        sample = evaluation.get_sample_params(self.db)
        queries = evaluation.build_benchmark_queries(sample)
        rows = evaluation.benchmark_indexes(self.db, queries, warmup=2, runs=10)
        self.assertEqual(len(rows), 7)
        for row in rows:
            self.assertIn("SCAN", row["plan_without_index"])
            self.assertIn("SEARCH", row["plan_with_index"])
            self.assertIn(row["target_index"], row["plan_with_index"])

    def test_generated_reports_and_charts_exist(self):
        summary_path = PROJECT_DIR / "results" / "evaluation_summary.json"
        self.assertTrue(summary_path.exists(), "Run evaluation.py before running artifact checks")
        data = json.loads(summary_path.read_text(encoding="utf-8"))
        self.assertEqual(len(data["index_benchmark"]), 7)
        self.assertEqual(len(data["scalability_5x"]), 4)
        for svg_name in (
            "index_speedup_comparison.svg",
            "popular_models_revenue.svg",
            "deposit_by_credit_tier.svg",
        ):
            svg = PROJECT_DIR / "charts" / svg_name
            self.assertTrue(svg.exists() and svg.stat().st_size > 1000, f"Missing or empty {svg_name}")


if __name__ == "__main__":
    unittest.main()
