"""DSC5003 Member 4 — Step 2: SQL Analytics & Index Performance Evaluation.

Uses only the Python standard library so it runs cleanly in any Python 3.10+
environment without extra dependencies.

Outputs written under ./results/ and ./charts/:
  - results/popular_models.csv
  - results/overdue_summary.csv
  - results/overdue_orders.csv
  - results/deposit_by_status.csv
  - results/deposit_by_credit_tier.csv
  - results/index_benchmark.csv
  - results/scalability_benchmark.csv
  - results/evaluation_summary.json
  - results/evaluation_report.md
  - charts/index_speedup_comparison.svg
  - charts/popular_models_revenue.svg
  - charts/deposit_by_credit_tier.svg
"""

import argparse
import csv
from datetime import datetime
from html import escape
import json
from pathlib import Path
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time

PROJECT_DIR = Path(__file__).resolve().parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from src import analytics  # noqa: E402


DEFAULT_DB_CANDIDATES = (
    PROJECT_DIR / "data" / "camera_rental_imported.db",
    PROJECT_DIR.parent / "camera_rental_imported.db",
)

SECONDARY_INDEXES = (
    "idx_orders_user_status",
    "idx_orders_dates",
    "idx_order_items_asset",
    "idx_ledger_order_created",
    "idx_maintenance_asset_time",
    "idx_credit_score",
    "idx_claim_status",
)


def resolve_db_path(explicit_path=None):
    if explicit_path:
        path = Path(explicit_path).expanduser().resolve()
        if not path.exists():
            raise FileNotFoundError(f"Database not found: {path}")
        return path
    for candidate in DEFAULT_DB_CANDIDATES:
        if candidate.exists():
            return candidate.resolve()
    raise FileNotFoundError(
        "Could not locate camera_rental_imported.db. Pass --db /path/to/camera_rental_imported.db"
    )


def write_csv(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fieldnames = list(rows[0].keys())
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def get_sample_params(db_path):
    """Pick deterministic, real keys from the database for benchmark queries."""
    with analytics.readonly_conn(db_path) as con:
        user_id = con.execute(
            "SELECT user_id FROM rental_orders WHERE status = 'COMPLETED' GROUP BY user_id ORDER BY COUNT(*) DESC LIMIT 1"
        ).fetchone()[0]
        asset_unit_id = con.execute(
            "SELECT asset_unit_id FROM rental_order_items GROUP BY asset_unit_id ORDER BY COUNT(*) DESC LIMIT 1"
        ).fetchone()[0]
        order_id = con.execute(
            "SELECT order_id FROM ledger_entries GROUP BY order_id ORDER BY COUNT(*) DESC LIMIT 1"
        ).fetchone()[0]
        maint_unit_id = con.execute(
            "SELECT asset_unit_id FROM maintenance_records GROUP BY asset_unit_id ORDER BY COUNT(*) DESC LIMIT 1"
        ).fetchone()[0]
    return {
        "user_id": user_id,
        "asset_unit_id": asset_unit_id,
        "order_id": order_id,
        "maint_unit_id": maint_unit_id,
    }


def build_benchmark_queries(sample):
    """Representative workload covering M1's 3 queries + M3/M4 application queries."""
    return [
        {
            "id": "Q1",
            "name": "Orders by user & status (M1)",
            "target_index": "idx_orders_user_status",
            "sql": (
                "SELECT order_id, status, start_at, due_at "
                "FROM rental_orders WHERE user_id = ? AND status = ?"
            ),
            "params": (sample["user_id"], "COMPLETED"),
        },
        {
            "id": "Q2",
            "name": "High credit score accounts (M1)",
            "target_index": "idx_credit_score",
            "sql": "SELECT user_id, credit_score FROM credit_accounts WHERE credit_score >= ?",
            "params": (750,),
        },
        {
            "id": "Q3",
            "name": "Rental history by camera unit (M1)",
            "target_index": "idx_order_items_asset",
            "sql": (
                "SELECT order_id, daily_rate, rental_days "
                "FROM rental_order_items WHERE asset_unit_id = ?"
            ),
            "params": (sample["asset_unit_id"],),
        },
        {
            "id": "Q4",
            "name": "Order ledger trail sorted by time (M4)",
            "target_index": "idx_ledger_order_created",
            "sql": (
                "SELECT ledger_id, entry_type, amount, created_at "
                "FROM ledger_entries WHERE order_id = ? ORDER BY created_at"
            ),
            "params": (sample["order_id"],),
        },
        {
            "id": "Q5",
            "name": "Orders in date window (M4)",
            "target_index": "idx_orders_dates",
            "sql": (
                "SELECT order_id, user_id, status, start_at, due_at "
                "FROM rental_orders WHERE start_at >= ? AND start_at < ?"
            ),
            "params": ("2026-06-01 00:00:00", "2026-07-01 00:00:00"),
        },
        {
            "id": "Q6",
            "name": "Maintenance window conflict check (M3)",
            "target_index": "idx_maintenance_asset_time",
            "sql": (
                "SELECT maintenance_id, start_at, end_at "
                "FROM maintenance_records "
                "WHERE asset_unit_id = ? AND start_at < ? AND end_at > ?"
            ),
            "params": (sample["maint_unit_id"], "2026-07-01 00:00:00", "2025-01-01 00:00:00"),
        },
        {
            "id": "Q7",
            "name": "Open damage claims filter (M4)",
            "target_index": "idx_claim_status",
            "sql": (
                "SELECT claim_id, order_id, assessed_amount "
                "FROM damage_claims WHERE status = ?"
            ),
            "params": ("OPEN",),
        },
    ]


def explain_plan(con, sql, params):
    rows = con.execute(f"EXPLAIN QUERY PLAN {sql}", params).fetchall()
    return " | ".join(r["detail"] for r in rows)


def time_query(con, sql, params, warmup=10, runs=200):
    for _ in range(warmup):
        con.execute(sql, params).fetchall()
    timings_ms = []
    row_count = 0
    for _ in range(runs):
        t0 = time.perf_counter()
        res = con.execute(sql, params).fetchall()
        t1 = time.perf_counter()
        row_count = len(res)
        timings_ms.append((t1 - t0) * 1000.0)
    timings_sorted = sorted(timings_ms)
    p95_idx = min(len(timings_sorted) - 1, int(0.95 * len(timings_sorted)))
    return {
        "rows_returned": row_count,
        "median_ms": round(statistics.median(timings_ms), 4),
        "mean_ms": round(statistics.mean(timings_ms), 4),
        "p95_ms": round(timings_sorted[p95_idx], 4),
    }


def benchmark_indexes(db_path, queries, warmup=10, runs=200):
    """Compare EXPLAIN QUERY PLAN and execution latency with vs. without M1 secondary indexes."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        db_indexed = tmp / "indexed.db"
        db_unindexed = tmp / "unindexed.db"
        shutil.copy2(db_path, db_indexed)
        shutil.copy2(db_path, db_unindexed)

        con_no = sqlite3.connect(db_unindexed)
        con_no.row_factory = sqlite3.Row
        for idx_name in SECONDARY_INDEXES:
            con_no.execute(f"DROP INDEX IF EXISTS {idx_name}")
        con_no.commit()

        con_yes = sqlite3.connect(db_indexed)
        con_yes.row_factory = sqlite3.Row
        con_yes.execute("ANALYZE")
        con_yes.commit()

        results = []
        try:
            for q in queries:
                plan_no = explain_plan(con_no, q["sql"], q["params"])
                plan_yes = explain_plan(con_yes, q["sql"], q["params"])
                t_no = time_query(con_no, q["sql"], q["params"], warmup=warmup, runs=runs)
                t_yes = time_query(con_yes, q["sql"], q["params"], warmup=warmup, runs=runs)
                speedup = round(t_no["median_ms"] / t_yes["median_ms"], 2) if t_yes["median_ms"] > 0 else 0.0
                results.append(
                    {
                        "query_id": q["id"],
                        "query_name": q["name"],
                        "target_index": q["target_index"],
                        "rows_returned": t_yes["rows_returned"],
                        "no_index_median_ms": t_no["median_ms"],
                        "no_index_mean_ms": t_no["mean_ms"],
                        "no_index_p95_ms": t_no["p95_ms"],
                        "indexed_median_ms": t_yes["median_ms"],
                        "indexed_mean_ms": t_yes["mean_ms"],
                        "indexed_p95_ms": t_yes["p95_ms"],
                        "speedup_x": speedup,
                        "plan_without_index": plan_no,
                        "plan_with_index": plan_yes,
                    }
                )
        finally:
            con_no.close()
            con_yes.close()
    return results


def benchmark_scalability(db_path, queries, scale_factor=5, warmup=5, runs=100):
    """Clone orders/items/ledger/claims/maintenance in a temp DB to test 5x scale-up latency."""
    selected = [q for q in queries if q["id"] in ("Q1", "Q3", "Q4", "Q5")]
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        scaled_db = tmp / f"scaled_{scale_factor}x.db"
        shutil.copy2(db_path, scaled_db)

        con = sqlite3.connect(scaled_db)
        con.execute("PRAGMA foreign_keys = OFF")
        base_orders = con.execute("SELECT * FROM rental_orders").fetchall()
        base_items = con.execute("SELECT * FROM rental_order_items").fetchall()
        base_ledger = con.execute("SELECT * FROM ledger_entries").fetchall()

        for k in range(1, scale_factor):
            suffix = f"_S{k}"
            con.executemany(
                "INSERT INTO rental_orders VALUES (?,?,?,?,?,?,?,?,?,?)",
                [(r[0] + suffix, *r[1:]) for r in base_orders],
            )
            con.executemany(
                "INSERT INTO rental_order_items VALUES (?,?,?,?,?,?)",
                [(r[0] + suffix, r[1] + suffix, *r[2:]) for r in base_items],
            )
            con.executemany(
                "INSERT INTO ledger_entries VALUES (?,?,?,?,?,?,?)",
                [(r[0] + suffix, r[1] + suffix, *r[2:]) for r in base_ledger],
            )
        con.commit()
        total_orders = con.execute("SELECT COUNT(*) FROM rental_orders").fetchone()[0]
        total_ledger = con.execute("SELECT COUNT(*) FROM ledger_entries").fetchone()[0]
        con.close()

        bench_5x = benchmark_indexes(scaled_db, selected, warmup=warmup, runs=runs)
        for row in bench_5x:
            row["scale_factor"] = f"{scale_factor}x"
            row["total_orders_in_db"] = total_orders
            row["total_ledger_in_db"] = total_ledger
    return bench_5x


# ---------------------------------------------------------------------------
# Clean, low-saturation SVG chart generators (zero external dependencies)
# ---------------------------------------------------------------------------

def render_index_speedup_svg(bench_rows, out_path):
    """Horizontal grouped bar chart comparing No-Index vs Indexed median latency (ms)."""
    width, height = 920, 480
    left, right, top, bottom = 270, 120, 82, 55
    plot_w = width - left - right
    plot_h = height - top - bottom
    max_val = max(max(r["no_index_median_ms"], r["indexed_median_ms"]) for r in bench_rows) * 1.15
    if max_val <= 0:
        max_val = 1.0

    row_step = plot_h / len(bench_rows)
    bar_h = min(16, row_step * 0.30)

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        '<text x="36" y="38" font-family="Arial, Helvetica, sans-serif" font-size="20" font-weight="bold" fill="#1E2D33">'
        'Query Latency: Without vs. With M1 Secondary Indexes</text>',
        '<text x="36" y="60" font-family="Arial, Helvetica, sans-serif" font-size="12.5" fill="#5A686E">'
        'Median execution time over 200 warm runs (ms, lower is better) — camera_rental_imported.db (5,000 orders)</text>',
        # Legend
        f'<rect x="{width - 310}" y="22" width="14" height="12" rx="2" fill="#9BB0B8"/>',
        f'<text x="{width - 290}" y="33" font-family="Arial, Helvetica, sans-serif" font-size="12" fill="#37474F">Without secondary indexes</text>',
        f'<rect x="{width - 310}" y="42" width="14" height="12" rx="2" fill="#2A6270"/>',
        f'<text x="{width - 290}" y="53" font-family="Arial, Helvetica, sans-serif" font-size="12" fill="#37474F">With M1 secondary indexes</text>',
    ]

    # Grid lines
    for i in range(5):
        val = max_val * i / 4.0
        x = left + (plot_w * i / 4.0)
        parts.append(f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{height - bottom}" stroke="#E6ECEE" stroke-width="1"/>')
        parts.append(
            f'<text x="{x:.1f}" y="{height - bottom + 20}" text-anchor="middle" '
            f'font-family="Arial, Helvetica, sans-serif" font-size="11" fill="#6E7C82">{val:.2f} ms</text>'
        )

    for idx, r in enumerate(bench_rows):
        cy = top + row_step * idx + row_step / 2.0
        w_no = (r["no_index_median_ms"] / max_val) * plot_w
        w_yes = (r["indexed_median_ms"] / max_val) * plot_w
        label = f"{r['query_id']}: {r['query_name']}"
        parts.append(
            f'<text x="{left - 12}" y="{cy + 4:.1f}" text-anchor="end" '
            f'font-family="Arial, Helvetica, sans-serif" font-size="12" fill="#1E2D33">{escape(label)}</text>'
        )
        # No-index bar
        parts.append(
            f'<rect x="{left}" y="{cy - bar_h - 2:.1f}" width="{max(w_no, 2):.1f}" height="{bar_h:.1f}" rx="2" fill="#9BB0B8"/>'
        )
        parts.append(
            f'<text x="{left + max(w_no, 2) + 6:.1f}" y="{cy - 4:.1f}" '
            f'font-family="Arial, Helvetica, sans-serif" font-size="11" fill="#5A686E">{r["no_index_median_ms"]:.3f} ms</text>'
        )
        # Indexed bar
        parts.append(
            f'<rect x="{left}" y="{cy + 2:.1f}" width="{max(w_yes, 2):.1f}" height="{bar_h:.1f}" rx="2" fill="#2A6270"/>'
        )
        parts.append(
            f'<text x="{left + max(w_yes, 2) + 6:.1f}" y="{cy + bar_h:.1f}" '
            f'font-family="Arial, Helvetica, sans-serif" font-size="11" font-weight="bold" fill="#2A6270">'
            f'{r["indexed_median_ms"]:.3f} ms ({r["speedup_x"]}x faster)</text>'
        )

    parts.append("</svg>")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(parts), encoding="utf-8")


def render_popular_models_svg(models_rows, out_path):
    """Horizontal bar chart of top 10 camera models by rental count, annotated with gross revenue."""
    top10 = models_rows[:10]
    width, height = 920, 470
    left, right, top, bottom = 235, 165, 76, 50
    plot_w = width - left - right
    plot_h = height - top - bottom
    max_val = max(r["rental_count"] for r in top10) * 1.12
    row_step = plot_h / len(top10)
    bar_h = min(22, row_step * 0.58)

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        '<text x="36" y="38" font-family="Arial, Helvetica, sans-serif" font-size="20" font-weight="bold" fill="#1E2D33">'
        'Top 10 Most Rented Camera Models</text>',
        '<text x="36" y="59" font-family="Arial, Helvetica, sans-serif" font-size="12.5" fill="#5A686E">'
        'Non-cancelled order items grouped by model (SQL JOIN / GROUP BY) with gross rental revenue</text>',
    ]

    for i in range(5):
        val = int(round(max_val * i / 4.0))
        x = left + (plot_w * i / 4.0)
        parts.append(f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{height - bottom}" stroke="#E6ECEE" stroke-width="1"/>')
        parts.append(
            f'<text x="{x:.1f}" y="{height - bottom + 20}" text-anchor="middle" '
            f'font-family="Arial, Helvetica, sans-serif" font-size="11" fill="#6E7C82">{val}</text>'
        )

    for idx, r in enumerate(top10):
        cy = top + row_step * idx + row_step / 2.0
        w = (r["rental_count"] / max_val) * plot_w
        label = f"{r['brand']} {r['model_name']}"
        parts.append(
            f'<text x="{left - 12}" y="{cy + 4:.1f}" text-anchor="end" '
            f'font-family="Arial, Helvetica, sans-serif" font-size="12" fill="#1E2D33">{escape(label)}</text>'
        )
        parts.append(
            f'<rect x="{left}" y="{cy - bar_h / 2:.1f}" width="{w:.1f}" height="{bar_h:.1f}" rx="3" fill="#3B6E7C"/>'
        )
        parts.append(
            f'<text x="{left + w + 8:.1f}" y="{cy + 4:.1f}" '
            f'font-family="Arial, Helvetica, sans-serif" font-size="11.5" fill="#2F3E44">'
            f'{r["rental_count"]} rentals | {r["gross_rental_revenue"]:,.0f}</text>'
        )

    parts.append("</svg>")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(parts), encoding="utf-8")


def render_deposit_tiers_svg(tier_rows, out_path):
    """Grouped vertical bar chart: average base deposit vs average held deposit by credit tier."""
    width, height = 900, 440
    left, right, top, bottom = 85, 45, 85, 95
    plot_w = width - left - right
    plot_h = height - top - bottom
    max_val = max(r["avg_base_deposit"] for r in tier_rows) * 1.18
    group_w = plot_w / len(tier_rows)
    bar_w = min(40, group_w * 0.28)

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        '<text x="36" y="38" font-family="Arial, Helvetica, sans-serif" font-size="20" font-weight="bold" fill="#1E2D33">'
        'Average Base Deposit vs. Held Deposit by Credit Tier</text>',
        '<text x="36" y="59" font-family="Arial, Helvetica, sans-serif" font-size="12.5" fill="#5A686E">'
        'Credit-based deposit reduction across all 5,000 simulated deposit holds (SQL JOIN / GROUP BY)</text>',
        f'<rect x="{width - 260}" y="22" width="14" height="12" rx="2" fill="#A9BCC2"/>',
        f'<text x="{width - 240}" y="33" font-family="Arial, Helvetica, sans-serif" font-size="12" fill="#37474F">Avg Base Deposit</text>',
        f'<rect x="{width - 260}" y="42" width="14" height="12" rx="2" fill="#2A6270"/>',
        f'<text x="{width - 240}" y="53" font-family="Arial, Helvetica, sans-serif" font-size="12" fill="#37474F">Avg Held Deposit</text>',
    ]

    for i in range(5):
        val = max_val * i / 4.0
        y = height - bottom - (plot_h * i / 4.0)
        parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{width - right}" y2="{y:.1f}" stroke="#E6ECEE" stroke-width="1"/>')
        parts.append(
            f'<text x="{left - 10}" y="{y + 4:.1f}" text-anchor="end" '
            f'font-family="Arial, Helvetica, sans-serif" font-size="11" fill="#6E7C82">{val:,.0f}</text>'
        )

    for idx, r in enumerate(tier_rows):
        cx = left + group_w * idx + group_w / 2.0
        h_base = (r["avg_base_deposit"] / max_val) * plot_h
        h_held = (r["avg_held_amount"] / max_val) * plot_h
        y_base = height - bottom - h_base
        y_held = height - bottom - h_held

        parts.append(f'<rect x="{cx - bar_w - 3:.1f}" y="{y_base:.1f}" width="{bar_w:.1f}" height="{h_base:.1f}" rx="2" fill="#A9BCC2"/>')
        parts.append(f'<text x="{cx - bar_w / 2 - 3:.1f}" y="{y_base - 6:.1f}" text-anchor="middle" font-family="Arial, Helvetica, sans-serif" font-size="10.5" fill="#5A686E">{r["avg_base_deposit"]:,.0f}</text>')

        parts.append(f'<rect x="{cx + 3:.1f}" y="{y_held:.1f}" width="{bar_w:.1f}" height="{h_held:.1f}" rx="2" fill="#2A6270"/>')
        parts.append(f'<text x="{cx + bar_w / 2 + 3:.1f}" y="{y_held - 6:.1f}" text-anchor="middle" font-family="Arial, Helvetica, sans-serif" font-size="10.5" font-weight="bold" fill="#2A6270">{r["avg_held_amount"]:,.0f}</text>')

        parts.append(
            f'<text x="{cx:.1f}" y="{height - bottom + 20}" text-anchor="middle" '
            f'font-family="Arial, Helvetica, sans-serif" font-size="11.5" font-weight="bold" fill="#1E2D33">'
            f'{escape(r["rule_name"])}</text>'
        )
        parts.append(
            f'<text x="{cx:.1f}" y="{height - bottom + 36}" text-anchor="middle" '
            f'font-family="Arial, Helvetica, sans-serif" font-size="10.5" fill="#6E7C82">'
            f'Score {r["min_score"]}-{r["max_score"]} (n={r["order_count"]})</text>'
        )
        parts.append(
            f'<text x="{cx:.1f}" y="{height - bottom + 52}" text-anchor="middle" '
            f'font-family="Arial, Helvetica, sans-serif" font-size="10.5" fill="#2A6270">'
            f'Exempt {int(round(r["exemption_rate"] * 100))}% | Cap {r["exemption_cap"]:,.0f}</text>'
        )

    parts.append("</svg>")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(parts), encoding="utf-8")


def write_markdown_report(out_path, summary):
    lines = [
        "# DSC5003 Member 4 — SQL Analytics & Query Performance Evaluation",
        "",
        f"- **Generated at:** {summary['generated_at']}",
        f"- **Database evaluated:** `{summary['database']}` (simulated teaching dataset)",
        f"- **Benchmark setup:** 10 warmup runs + {summary['benchmark_runs']} timed runs per query via `time.perf_counter()`",
        "",
        "## 1. Index Effectiveness Benchmark (Without vs. With M1 Secondary Indexes)",
        "",
        "| ID | Query | Target Index | Rows | No-Index Median (ms) | Indexed Median (ms) | Speedup |",
        "|---|---|---|---:|---:|---:|---:|",
    ]
    for r in summary["index_benchmark"]:
        lines.append(
            f"| {r['query_id']} | {r['query_name']} | `{r['target_index']}` | {r['rows_returned']} "
            f"| {r['no_index_median_ms']:.4f} | {r['indexed_median_ms']:.4f} | **{r['speedup_x']}x** |"
        )

    lines.extend([
        "",
        "### EXPLAIN QUERY PLAN Verification",
        "",
    ])
    for r in summary["index_benchmark"]:
        lines.append(f"- **{r['query_id']} ({r['query_name']})**")
        lines.append(f"  - Without secondary indexes: `{r['plan_without_index']}`")
        lines.append(f"  - With M1 secondary indexes: `{r['plan_with_index']}`")

    lines.extend([
        "",
        "## 2. Scalability Check (5x Synthetic Scale-Up: 25,000 Orders)",
        "",
        "| ID | Query | No-Index Median (ms) | Indexed Median (ms) | Speedup at 5x |",
        "|---|---|---:|---:|---:|",
    ])
    for r in summary["scalability_5x"]:
        lines.append(
            f"| {r['query_id']} | {r['query_name']} | {r['no_index_median_ms']:.4f} "
            f"| {r['indexed_median_ms']:.4f} | **{r['speedup_x']}x** |"
        )

    lines.extend([
        "",
        "## 3. Analytical SQL Summary (JOIN / GROUP BY)",
        "",
        "### Top 5 Popular Camera Models",
        "",
        "| Brand | Model | Rentals | Total Days | Gross Rental Revenue |",
        "|---|---|---:|---:|---:|",
    ])
    for r in summary["popular_models"][:5]:
        lines.append(
            f"| {r['brand']} | {r['model_name']} | {r['rental_count']} "
            f"| {r['total_rental_days']} | {r['gross_rental_revenue']:,.2f} |"
        )

    lines.extend([
        "",
        "### Overdue Orders Summary (`v_overdue_orders` JOIN `rental_orders`)",
        "",
        "| Order Status | Count | Avg Overdue Days | Max Overdue Days | Total Late Fee |",
        "|---|---:|---:|---:|---:|",
    ])
    for r in summary["overdue_summary"]:
        lines.append(
            f"| {r['status']} | {r['order_count']} | {r['avg_overdue_days']} "
            f"| {r['max_overdue_days']} | {r['total_late_fee']:,.2f} |"
        )

    lines.extend([
        "",
        "### Deposit Statistics by Hold Status",
        "",
        "| Hold Status | Holds | Total Held | Total Released | Total Captured | Capture Rate (%) |",
        "|---|---:|---:|---:|---:|---:|",
    ])
    for r in summary["deposit_by_status"]:
        lines.append(
            f"| {r['status']} | {r['hold_count']} | {r['total_held_amount']:,.2f} "
            f"| {r['total_released_amount']:,.2f} | {r['total_captured_amount']:,.2f} | {r['capture_rate_pct']}% |"
        )

    lines.extend([
        "",
        "> **Data quality note (aligned with M2):** In the supplied synthetic dataset, the 891 historical `HELD` deposit rows already carry non-zero `released_amount` values equal to `held_amount`. These records are reported as-is without silent mutation.",
        "",
    ])
    out_path.write_text("\n".join(lines), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description="Run DSC5003 M4 SQL analytics and index benchmarks.")
    parser.add_argument("--db", default=None, help="Path to camera_rental_imported.db")
    parser.add_argument("--runs", type=int, default=200, help="Timed runs per query (default: 200)")
    args = parser.parse_args()

    db_path = resolve_db_path(args.db)
    results_dir = PROJECT_DIR / "results"
    charts_dir = PROJECT_DIR / "charts"
    results_dir.mkdir(parents=True, exist_ok=True)
    charts_dir.mkdir(parents=True, exist_ok=True)

    # 1. Analytical SQL queries (JOIN / GROUP BY)
    popular_models = analytics.query_popular_models(db_path, limit=30)
    overdue_summary = analytics.query_overdue_summary(db_path)
    overdue_orders = analytics.query_overdue_orders(db_path, limit=50)
    deposit_by_status = analytics.query_deposit_by_status(db_path)
    deposit_by_tier = analytics.query_deposit_by_credit_tier(db_path)

    write_csv(results_dir / "popular_models.csv", popular_models)
    write_csv(results_dir / "overdue_summary.csv", overdue_summary)
    write_csv(results_dir / "overdue_orders.csv", overdue_orders)
    write_csv(results_dir / "deposit_by_status.csv", deposit_by_status)
    write_csv(results_dir / "deposit_by_credit_tier.csv", deposit_by_tier)

    # 2. Index benchmark (1x) + scalability check (5x)
    sample = get_sample_params(db_path)
    queries = build_benchmark_queries(sample)
    index_bench = benchmark_indexes(db_path, queries, warmup=10, runs=args.runs)
    scale_5x = benchmark_scalability(db_path, queries, scale_factor=5, warmup=5, runs=max(50, args.runs // 2))

    write_csv(results_dir / "index_benchmark.csv", index_bench)
    write_csv(results_dir / "scalability_benchmark.csv", scale_5x)

    summary = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "database": str(db_path),
        "benchmark_runs": args.runs,
        "sample_parameters": sample,
        "index_benchmark": index_bench,
        "scalability_5x": scale_5x,
        "popular_models": popular_models[:10],
        "overdue_summary": overdue_summary,
        "deposit_by_status": deposit_by_status,
        "deposit_by_credit_tier": deposit_by_tier,
    }
    (results_dir / "evaluation_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    write_markdown_report(results_dir / "evaluation_report.md", summary)

    # 3. Generate clean vector SVG charts
    render_index_speedup_svg(index_bench, charts_dir / "index_speedup_comparison.svg")
    render_popular_models_svg(popular_models, charts_dir / "popular_models_revenue.svg")
    render_deposit_tiers_svg(deposit_by_tier, charts_dir / "deposit_by_credit_tier.svg")

    print(f"Evaluation complete on: {db_path}")
    print(f"Saved CSV/JSON/MD reports to: {results_dir}")
    print(f"Saved SVG charts to: {charts_dir}")
    print("\n--- Index Benchmark (1x: 5,000 orders) ---")
    for r in index_bench:
        print(
            f"{r['query_id']} ({r['target_index']}): "
            f"no-idx={r['no_index_median_ms']:.4f}ms -> idx={r['indexed_median_ms']:.4f}ms "
            f"({r['speedup_x']}x faster)"
        )
    print("\n--- Scalability Benchmark (5x: 25,000 orders) ---")
    for r in scale_5x:
        print(
            f"{r['query_id']} (5x): "
            f"no-idx={r['no_index_median_ms']:.4f}ms -> idx={r['indexed_median_ms']:.4f}ms "
            f"({r['speedup_x']}x faster)"
        )


if __name__ == "__main__":
    main()
