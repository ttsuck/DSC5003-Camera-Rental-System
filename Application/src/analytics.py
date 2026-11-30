"""Read-only analytical and search SQL queries for the DSC5003 Camera Rental app.

All queries use parameterized SQL and explicit PRAGMA foreign_keys = ON.
Business workflows (booking, checkout, return, deposit calculation) remain in
M3's src/rental_service.py and are never duplicated here.
"""

from contextlib import contextmanager
from pathlib import Path
import sqlite3


@contextmanager
def readonly_conn(db_path):
    """Open a read-only SQLite connection with Row access."""
    resolved = Path(db_path).resolve()
    con = sqlite3.connect(f"{resolved.as_uri()}?mode=ro", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA foreign_keys = ON")
        yield con
    finally:
        con.close()


def _rows_to_dicts(cursor):
    return [dict(row) for row in cursor.fetchall()]


def get_overview_kpis(db_path):
    """Return high-level counts for the dashboard header."""
    with readonly_conn(db_path) as con:
        return {
            "total_models": con.execute("SELECT COUNT(*) FROM camera_models").fetchone()[0],
            "total_units": con.execute("SELECT COUNT(*) FROM camera_units").fetchone()[0],
            "available_units": con.execute(
                "SELECT COUNT(*) FROM camera_units WHERE status = 'AVAILABLE'"
            ).fetchone()[0],
            "total_users": con.execute(
                "SELECT COUNT(*) FROM users WHERE role = 'CUSTOMER'"
            ).fetchone()[0],
            "total_orders": con.execute("SELECT COUNT(*) FROM rental_orders").fetchone()[0],
            "open_orders": con.execute(
                "SELECT COUNT(*) FROM rental_orders "
                "WHERE status IN ('CONFIRMED', 'ACTIVE', 'OVERDUE', 'RETURN_PENDING_INSPECTION')"
            ).fetchone()[0],
            "overdue_orders": con.execute(
                "SELECT COUNT(*) FROM v_overdue_orders"
            ).fetchone()[0],
        }


def get_catalog_units(db_path, brand=None, category=None, status=None, search=None):
    """List camera units joined with model metadata using optional filters."""
    sql = """
        SELECT
            cu.asset_unit_id,
            cu.serial_no,
            cm.model_id,
            cm.brand,
            cm.model_name,
            cm.category,
            cm.daily_rate,
            cm.base_deposit,
            cm.replacement_value,
            cu.condition,
            cu.status,
            cu.purchase_date
        FROM camera_units cu
        JOIN camera_models cm ON cm.model_id = cu.model_id
        WHERE 1 = 1
    """
    params = []
    if brand and brand != "All":
        sql += " AND cm.brand = ?"
        params.append(brand)
    if category and category != "All":
        sql += " AND cm.category = ?"
        params.append(category)
    if status and status != "All":
        sql += " AND cu.status = ?"
        params.append(status)
    if search:
        like = f"%{search.strip()}%"
        sql += " AND (cm.model_name LIKE ? OR cm.brand LIKE ? OR cu.asset_unit_id LIKE ? OR cu.serial_no LIKE ?)"
        params.extend([like, like, like, like])
    sql += " ORDER BY cm.brand, cm.model_name, cu.asset_unit_id"
    with readonly_conn(db_path) as con:
        return _rows_to_dicts(con.execute(sql, params))


def get_filter_options(db_path):
    """Return distinct filter options for UI dropdowns."""
    with readonly_conn(db_path) as con:
        brands = [r[0] for r in con.execute("SELECT DISTINCT brand FROM camera_models ORDER BY brand")]
        categories = [r[0] for r in con.execute("SELECT DISTINCT category FROM camera_models ORDER BY category")]
        unit_statuses = [r[0] for r in con.execute("SELECT DISTINCT status FROM camera_units ORDER BY status")]
        order_statuses = [r[0] for r in con.execute("SELECT DISTINCT status FROM rental_orders ORDER BY status")]
    return {
        "brands": brands,
        "categories": categories,
        "unit_statuses": unit_statuses,
        "order_statuses": order_statuses,
    }


def list_active_customers(db_path, limit=200):
    """Return active CUSTOMER accounts with their credit score and matched rule."""
    sql = """
        SELECT
            u.user_id,
            u.name,
            u.email,
            ca.credit_score,
            ca.outstanding_amount,
            cr.rule_name,
            cr.exemption_rate,
            cr.exemption_cap
        FROM users u
        JOIN credit_accounts ca ON ca.user_id = u.user_id
        JOIN credit_rules cr ON ca.credit_score BETWEEN cr.min_score AND cr.max_score
        WHERE u.status = 'ACTIVE' AND u.role = 'CUSTOMER'
        ORDER BY u.user_id
        LIMIT ?
    """
    with readonly_conn(db_path) as con:
        return _rows_to_dicts(con.execute(sql, (limit,)))


def list_orders_by_status(db_path, statuses, limit=100):
    """List orders matching a tuple/list of statuses for checkout/return dropdowns."""
    placeholders = ",".join("?" for _ in statuses)
    sql = f"""
        SELECT
            o.order_id,
            o.user_id,
            u.name AS customer_name,
            o.status,
            o.start_at,
            o.due_at,
            o.actual_return_at,
            o.total_rental_amount,
            dh.held_amount,
            dh.released_amount,
            dh.captured_amount,
            dh.status AS deposit_status,
            GROUP_CONCAT(oi.asset_unit_id, ', ') AS unit_ids
        FROM rental_orders o
        JOIN users u ON u.user_id = o.user_id
        LEFT JOIN deposit_holds dh ON dh.order_id = o.order_id
        LEFT JOIN rental_order_items oi ON oi.order_id = o.order_id
        WHERE o.status IN ({placeholders})
        GROUP BY o.order_id
        ORDER BY o.created_at DESC, o.order_id DESC
        LIMIT ?
    """
    with readonly_conn(db_path) as con:
        return _rows_to_dicts(con.execute(sql, (*statuses, limit)))


def search_orders(db_path, order_id=None, user_query=None, status=None, start_from=None, start_to=None, limit=200):
    """Search orders with parameterized filters."""
    sql = """
        SELECT
            o.order_id,
            o.user_id,
            u.name AS customer_name,
            u.email AS customer_email,
            o.status,
            o.start_at,
            o.due_at,
            o.actual_return_at,
            o.total_rental_amount,
            o.late_fee,
            o.damage_amount,
            dh.held_amount,
            dh.released_amount,
            dh.captured_amount,
            dh.status AS deposit_status,
            GROUP_CONCAT(cm.brand || ' ' || cm.model_name, ', ') AS models
        FROM rental_orders o
        JOIN users u ON u.user_id = o.user_id
        LEFT JOIN deposit_holds dh ON dh.order_id = o.order_id
        LEFT JOIN rental_order_items oi ON oi.order_id = o.order_id
        LEFT JOIN camera_units cu ON cu.asset_unit_id = oi.asset_unit_id
        LEFT JOIN camera_models cm ON cm.model_id = cu.model_id
        WHERE 1 = 1
    """
    params = []
    if order_id and order_id.strip():
        sql += " AND o.order_id LIKE ?"
        params.append(f"%{order_id.strip()}%")
    if user_query and user_query.strip():
        like = f"%{user_query.strip()}%"
        sql += " AND (o.user_id LIKE ? OR u.name LIKE ? OR u.email LIKE ?)"
        params.extend([like, like, like])
    if status and status != "All":
        sql += " AND o.status = ?"
        params.append(status)
    if start_from and start_from.strip():
        sql += " AND o.start_at >= ?"
        params.append(start_from.strip())
    if start_to and start_to.strip():
        sql += " AND o.start_at <= ?"
        params.append(start_to.strip())
    sql += " GROUP BY o.order_id ORDER BY o.created_at DESC, o.order_id DESC LIMIT ?"
    params.append(limit)
    with readonly_conn(db_path) as con:
        return _rows_to_dicts(con.execute(sql, params))


def get_order_details(db_path, order_id):
    """Fetch complete order record, items, deposit hold, inspections, claims, and ledger."""
    with readonly_conn(db_path) as con:
        order = con.execute(
            """
            SELECT o.*, u.name AS customer_name, u.email AS customer_email, ca.credit_score
            FROM rental_orders o
            JOIN users u ON u.user_id = o.user_id
            LEFT JOIN credit_accounts ca ON ca.user_id = o.user_id
            WHERE o.order_id = ?
            """,
            (order_id,),
        ).fetchone()
        if order is None:
            return None
        items = _rows_to_dicts(
            con.execute(
                """
                SELECT oi.order_item_id, oi.asset_unit_id, cu.serial_no, cm.brand,
                       cm.model_name, oi.daily_rate, oi.rental_days, oi.line_total, cu.status AS unit_status
                FROM rental_order_items oi
                JOIN camera_units cu ON cu.asset_unit_id = oi.asset_unit_id
                JOIN camera_models cm ON cm.model_id = cu.model_id
                WHERE oi.order_id = ?
                ORDER BY oi.order_item_id
                """,
                (order_id,),
            )
        )
        deposit = con.execute(
            "SELECT * FROM deposit_holds WHERE order_id = ?", (order_id,)
        ).fetchone()
        inspections = _rows_to_dicts(
            con.execute(
                "SELECT * FROM inspection_records WHERE order_id = ? ORDER BY inspected_at",
                (order_id,),
            )
        )
        claims = _rows_to_dicts(
            con.execute(
                "SELECT * FROM damage_claims WHERE order_id = ? ORDER BY assessed_at",
                (order_id,),
            )
        )
        ledger = _rows_to_dicts(
            con.execute(
                "SELECT * FROM ledger_entries WHERE order_id = ? ORDER BY created_at, rowid",
                (order_id,),
            )
        )
    return {
        "order": dict(order),
        "items": items,
        "deposit": dict(deposit) if deposit else None,
        "inspections": inspections,
        "claims": claims,
        "ledger": ledger,
    }


def query_popular_models(db_path, limit=15):
    """SQL JOIN + GROUP BY: popular camera models ranked by non-cancelled rental count and revenue."""
    sql = """
        SELECT
            cm.model_id,
            cm.brand,
            cm.model_name,
            cm.category,
            cm.daily_rate,
            COUNT(DISTINCT cu.asset_unit_id) AS units_rented,
            COUNT(oi.order_item_id) AS rental_count,
            SUM(oi.rental_days) AS total_rental_days,
            ROUND(AVG(oi.rental_days), 2) AS avg_rental_days,
            ROUND(SUM(oi.line_total), 2) AS gross_rental_revenue
        FROM rental_order_items oi
        JOIN rental_orders o ON o.order_id = oi.order_id
        JOIN camera_units cu ON cu.asset_unit_id = oi.asset_unit_id
        JOIN camera_models cm ON cm.model_id = cu.model_id
        WHERE o.status NOT IN ('CANCELLED', 'DRAFT')
        GROUP BY cm.model_id, cm.brand, cm.model_name, cm.category, cm.daily_rate
        ORDER BY rental_count DESC, gross_rental_revenue DESC
        LIMIT ?
    """
    with readonly_conn(db_path) as con:
        return _rows_to_dicts(con.execute(sql, (limit,)))


def query_overdue_summary(db_path):
    """SQL JOIN + GROUP BY over v_overdue_orders: overdue counts, days, and late fees by order status."""
    sql = """
        SELECT
            o.status,
            COUNT(*) AS order_count,
            ROUND(AVG(vo.overdue_days), 2) AS avg_overdue_days,
            MAX(vo.overdue_days) AS max_overdue_days,
            ROUND(SUM(o.late_fee), 2) AS total_late_fee,
            ROUND(SUM(o.damage_amount), 2) AS total_damage_amount
        FROM v_overdue_orders vo
        JOIN rental_orders o ON o.order_id = vo.order_id
        GROUP BY o.status
        ORDER BY order_count DESC
    """
    with readonly_conn(db_path) as con:
        return _rows_to_dicts(con.execute(sql))


def query_overdue_orders(db_path, limit=50):
    """SQL JOIN over v_overdue_orders: detailed overdue orders ranked by overdue days and late fee."""
    sql = """
        SELECT
            vo.order_id,
            vo.user_id,
            u.name AS customer_name,
            o.status,
            o.start_at,
            vo.due_at,
            vo.actual_return_at,
            vo.overdue_days,
            o.late_fee,
            o.damage_amount,
            dh.held_amount,
            dh.captured_amount,
            GROUP_CONCAT(cm.brand || ' ' || cm.model_name, ', ') AS models
        FROM v_overdue_orders vo
        JOIN rental_orders o ON o.order_id = vo.order_id
        JOIN users u ON u.user_id = vo.user_id
        LEFT JOIN deposit_holds dh ON dh.order_id = vo.order_id
        LEFT JOIN rental_order_items oi ON oi.order_id = vo.order_id
        LEFT JOIN camera_units cu ON cu.asset_unit_id = oi.asset_unit_id
        LEFT JOIN camera_models cm ON cm.model_id = cu.model_id
        GROUP BY vo.order_id
        ORDER BY vo.overdue_days DESC, o.late_fee DESC
        LIMIT ?
    """
    with readonly_conn(db_path) as con:
        return _rows_to_dicts(con.execute(sql, (limit,)))


def query_deposit_by_status(db_path):
    """SQL GROUP BY: deposit totals and capture/release rates by deposit hold status."""
    sql = """
        SELECT
            dh.status,
            COUNT(*) AS hold_count,
            ROUND(SUM(dh.base_deposit), 2) AS total_base_deposit,
            ROUND(SUM(dh.held_amount), 2) AS total_held_amount,
            ROUND(SUM(dh.released_amount), 2) AS total_released_amount,
            ROUND(SUM(dh.captured_amount), 2) AS total_captured_amount,
            ROUND(AVG(dh.held_amount), 2) AS avg_held_amount,
            ROUND(
                CASE WHEN SUM(dh.held_amount) > 0
                     THEN 100.0 * SUM(dh.captured_amount) / SUM(dh.held_amount)
                     ELSE 0 END,
                2
            ) AS capture_rate_pct
        FROM deposit_holds dh
        GROUP BY dh.status
        ORDER BY hold_count DESC
    """
    with readonly_conn(db_path) as con:
        return _rows_to_dicts(con.execute(sql))


def query_deposit_by_credit_tier(db_path):
    """SQL JOIN + GROUP BY: deposit exemption and capture statistics across credit rule tiers."""
    sql = """
        SELECT
            cr.rule_id,
            cr.rule_name,
            cr.min_score,
            cr.max_score,
            cr.exemption_rate,
            cr.exemption_cap,
            COUNT(dh.deposit_hold_id) AS order_count,
            ROUND(AVG(dh.base_deposit), 2) AS avg_base_deposit,
            ROUND(AVG(dh.held_amount), 2) AS avg_held_amount,
            ROUND(AVG(dh.base_deposit - dh.held_amount), 2) AS avg_exemption_amount,
            ROUND(SUM(dh.held_amount), 2) AS total_held_amount,
            ROUND(SUM(dh.captured_amount), 2) AS total_captured_amount,
            ROUND(
                CASE WHEN SUM(dh.held_amount) > 0
                     THEN 100.0 * SUM(dh.captured_amount) / SUM(dh.held_amount)
                     ELSE 0 END,
                2
            ) AS capture_rate_pct
        FROM deposit_holds dh
        JOIN credit_accounts ca ON ca.user_id = dh.user_id
        JOIN credit_rules cr ON ca.credit_score BETWEEN cr.min_score AND cr.max_score
        GROUP BY cr.rule_id, cr.rule_name, cr.min_score, cr.max_score, cr.exemption_rate, cr.exemption_cap
        ORDER BY cr.min_score DESC
    """
    with readonly_conn(db_path) as con:
        return _rows_to_dicts(con.execute(sql))
