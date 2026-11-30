"""DSC5003 Member 4 — Step 1: Camera Rental Streamlit Application.

4 pages built directly on top of M3's src/rental_service.py (zero duplicated
business rules) and M4's read-only SQL queries in src/analytics.py:
  1. Camera Catalog & Availability
  2. Create Order, Checkout & Return
  3. Order Search & Ledger Details
  4. Management Reports & Query Performance

Run from DSC5003_M4/:
    streamlit run app.py
"""

from datetime import datetime, timedelta
import json
from pathlib import Path
import shutil
import sys

import streamlit as st

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from src import analytics  # noqa: E402
from src import rental_service as service  # noqa: E402

SOURCE_DB_CANDIDATES = (
    APP_DIR / "data" / "camera_rental_imported.db",
    APP_DIR.parent / "camera_rental_imported.db",
)
WORKING_DB_PATH = APP_DIR / "data" / "working_camera_rental.db"
EVAL_SUMMARY_PATH = APP_DIR / "results" / "evaluation_summary.json"


def find_source_db():
    for path in SOURCE_DB_CANDIDATES:
        if path.exists():
            return path.resolve()
    return None


def ensure_working_db(source_db, reset=False):
    WORKING_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    if reset or not WORKING_DB_PATH.exists():
        shutil.copy2(source_db, WORKING_DB_PATH)
    return WORKING_DB_PATH


def render_catalog_page(db_path):
    st.header("1. Camera Catalog & Availability")
    st.caption(
        "Browse the 30 camera models and 200 physical units, or check real-time availability "
        "for a rental window via M3's `find_available_units()`."
    )

    kpis = analytics.get_overview_kpis(db_path)
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Camera Models", kpis["total_models"])
    c2.metric("Physical Units", kpis["total_units"])
    c3.metric("Status = AVAILABLE", kpis["available_units"])
    c4.metric("Total Orders", f"{kpis['total_orders']:,}")

    tab_inv, tab_avail = st.tabs(["Unit Inventory", "Check Date-Range Availability (M3)"])

    with tab_inv:
        opts = analytics.get_filter_options(db_path)
        f1, f2, f3, f4 = st.columns([1.2, 1.2, 1.2, 1.8])
        brand = f1.selectbox("Brand", ["All"] + opts["brands"])
        category = f2.selectbox("Category", ["All"] + opts["categories"])
        status = f3.selectbox("Unit Status", ["All"] + opts["unit_statuses"])
        search = f4.text_input("Search model / unit ID / serial", placeholder="e.g., Sony, R6, UNIT0001")

        rows = analytics.get_catalog_units(
            db_path, brand=brand, category=category, status=status, search=search
        )
        st.write(f"Showing **{len(rows)}** camera unit(s).")
        st.dataframe(rows, use_container_width=True, hide_index=True)

    with tab_avail:
        st.write(
            "Calls `rental_service.find_available_units(db, start_at, due_at)` directly to exclude "
            "units with active loans, overlapping reservations, or scheduled maintenance."
        )
        col_a, col_b = st.columns(2)
        default_start = "2026-12-01 10:00:00"
        default_due = "2026-12-04 10:00:00"
        start_at = col_a.text_input("Rental Start (YYYY-MM-DD HH:MM:SS)", value=default_start, key="cat_start")
        due_at = col_b.text_input("Rental Due (YYYY-MM-DD HH:MM:SS)", value=default_due, key="cat_due")

        if st.button("Check Availability", type="primary"):
            try:
                avail = service.find_available_units(db_path, start_at.strip(), due_at.strip())
                st.success(f"Found {len(avail)} available unit(s) for {start_at} → {due_at}.")
                st.dataframe(avail, use_container_width=True, hide_index=True)
            except service.BusinessError as exc:
                st.error(f"Validation error: {exc}")


def render_workflow_page(db_path):
    st.header("2. Create Order, Checkout & Return")
    st.caption(
        "All state transitions, credit-based deposit quotes, overdue fees, damage claims, "
        "and atomic transactions execute through M3's `src/rental_service.py`."
    )

    tab_create, tab_checkout, tab_return = st.tabs(
        ["Create Order & Quote", "Checkout (CONFIRMED → ACTIVE)", "Return & Settlement"]
    )

    # --- Tab 1: Quote & Create Order ---
    with tab_create:
        customers = analytics.list_active_customers(db_path, limit=300)
        cust_labels = {
            f"{c['user_id']} — {c['name']} (Score {c['credit_score']}, {c['rule_name']})": c
            for c in customers
        }
        chosen_cust_label = st.selectbox("Select Active Customer", list(cust_labels.keys()))
        chosen_cust = cust_labels[chosen_cust_label]

        c1, c2, c3 = st.columns(3)
        booked_at = c1.text_input("Booking Time", value="2026-12-01 09:00:00", key="ord_booked")
        start_at = c2.text_input("Start Time", value="2026-12-02 10:00:00", key="ord_start")
        due_at = c3.text_input("Due Time", value="2026-12-05 10:00:00", key="ord_due")

        avail_units = []
        avail_err = None
        try:
            avail_units = service.find_available_units(db_path, start_at.strip(), due_at.strip())
        except service.BusinessError as exc:
            avail_err = str(exc)

        if avail_err:
            st.warning(f"Adjust rental period first: {avail_err}")
        elif not avail_units:
            st.info("No camera units are available in the selected window.")
        else:
            unit_map = {
                f"{u['asset_unit_id']} | {u['model_name']} (Rate {u['daily_rate']}/day, Base Dep {u['base_deposit']})": u["asset_unit_id"]
                for u in avail_units
            }
            selected_labels = st.multiselect(
                "Select Available Camera Unit(s)",
                options=list(unit_map.keys()),
                default=[list(unit_map.keys())[0]],
            )
            selected_unit_ids = [unit_map[lbl] for lbl in selected_labels]

            if selected_unit_ids:
                try:
                    q = service.quote_deposit(db_path, chosen_cust["user_id"], selected_unit_ids)
                    m1, m2, m3 = st.columns(3)
                    m1.metric("Matched Credit Rule", q["rule"])
                    m2.metric("Base Deposit", f"{q['base_deposit']:.2f}")
                    m3.metric("Required Deposit Hold", f"{q['held_amount']:.2f}")
                except service.BusinessError as exc:
                    st.error(f"Quote error: {exc}")

            if st.button("Confirm & Create Order", type="primary"):
                try:
                    res = service.create_order(
                        db_path,
                        chosen_cust["user_id"],
                        selected_unit_ids,
                        start_at.strip(),
                        due_at.strip(),
                        booked_at=booked_at.strip(),
                    )
                    st.success(
                        f"Order **{res['order_id']}** created (`{res['status']}`). "
                        f"Rental Amount: **{res['rental_amount']:.2f}**, "
                        f"Deposit Held: **{res['held_amount']:.2f}**."
                    )
                    st.json({k: str(v) for k, v in res.items()})
                except service.BusinessError as exc:
                    st.error(f"Order rejected: {exc}")

    # --- Tab 2: Checkout ---
    with tab_checkout:
        confirmed = analytics.list_orders_by_status(db_path, ("CONFIRMED",), limit=100)
        if not confirmed:
            st.info(
                "No `CONFIRMED` orders are currently waiting for pickup. "
                "Create a new order in the first tab to test checkout."
            )
        else:
            cmap = {
                f"{o['order_id']} | {o['user_id']} ({o['customer_name']}) | {o['start_at']} → {o['due_at']} | Units: {o['unit_ids']}": o
                for o in confirmed
            }
            sel_co_label = st.selectbox("Select Confirmed Order", list(cmap.keys()))
            sel_co = cmap[sel_co_label]

            col1, col2 = st.columns(2)
            checkout_at = col1.text_input(
                "Checkout Time (must be within [start_at, due_at))",
                value=sel_co["start_at"],
                key="co_time",
            )
            cond_score = col2.number_input(
                "Checkout Condition Score (0–100)", min_value=0, max_value=100, value=98, step=1
            )

            if st.button("Complete Checkout", type="primary"):
                try:
                    res = service.checkout_order(
                        db_path, sel_co["order_id"], checkout_at.strip(), int(cond_score)
                    )
                    st.success(f"Order **{res['order_id']}** checked out → status `{res['status']}`.")
                except service.BusinessError as exc:
                    st.error(f"Checkout rejected: {exc}")

    # --- Tab 3: Return & Settlement ---
    with tab_return:
        returnable = analytics.list_orders_by_status(
            db_path, ("ACTIVE", "OVERDUE", "RETURN_PENDING_INSPECTION"), limit=100
        )
        st.caption(
            "Note (aligned with M2 quality audit): Historical synthetic `HELD` rows with pre-populated "
            "`released_amount > 0` are intentionally rejected by M3's deposit invariant guard. "
            "Orders newly created & checked out in this app settle end-to-end."
        )
        if not returnable:
            st.info("No active or overdue orders awaiting return.")
        else:
            rmap = {
                f"{o['order_id']} | {o['status']} | {o['user_id']} | Due {o['due_at']} | Held {o['held_amount']} (Rel {o['released_amount']})": o
                for o in returnable
            }
            sel_ret_label = st.selectbox("Select Order to Return", list(rmap.keys()))
            sel_ret = rmap[sel_ret_label]

            order_units = [u.strip() for u in (sel_ret["unit_ids"] or "").split(",") if u.strip()]
            default_ret_time = sel_ret["due_at"]
            try:
                due_dt = datetime.strptime(sel_ret["due_at"], service.STAMP)
                default_ret_time = (due_dt + timedelta(days=1)).strftime(service.STAMP)
            except Exception:
                pass

            c1, c2, c3 = st.columns(3)
            returned_at = c1.text_input("Actual Return Time", value=default_ret_time, key="ret_time")
            ret_score = c2.number_input("Return Condition Score (0–100)", 0, 100, 90, 1)
            damage_amt = c3.number_input("Damage Amount", min_value=0.0, value=0.0, step=50.0)

            damaged_units = st.multiselect(
                "Damaged Unit(s) (required if Damage Amount > 0)",
                options=order_units,
                default=order_units[:1] if damage_amt > 0 and order_units else [],
            )
            notes = st.text_input("Inspection Notes", value="Normal return" if damage_amt == 0 else "Minor damage")

            if st.button("Process Return & Settle Deposit", type="primary"):
                try:
                    res = service.return_order(
                        db_path,
                        sel_ret["order_id"],
                        returned_at.strip(),
                        int(ret_score),
                        damage_amt,
                        damaged_unit_ids=damaged_units,
                        notes=notes.strip(),
                    )
                    st.success(f"Order **{res['order_id']}** settled → status `{res['status']}`.")
                    k1, k2, k3, k4 = st.columns(4)
                    k1.metric("Late Days", res["late_days"])
                    k2.metric("Late Fee", f"{res['late_fee']:.2f}")
                    k3.metric("Deposit Captured", f"{res['captured']:.2f}")
                    k4.metric("Deposit Released", f"{res['released']:.2f}")
                    if res["outstanding_added"] > 0:
                        st.warning(
                            f"Unpaid balance added to customer credit account: **{res['outstanding_added']:.2f}**"
                        )
                    st.json({k: str(v) for k, v in res.items()})
                except service.BusinessError as exc:
                    st.error(f"Return rejected: {exc}")


def render_search_page(db_path):
    st.header("3. Order Search & Ledger Details")
    opts = analytics.get_filter_options(db_path)

    c1, c2, c3, c4 = st.columns([1.2, 1.5, 1.2, 1.2])
    order_q = c1.text_input("Order ID", placeholder="e.g., ORD000007")
    user_q = c2.text_input("User ID / Name / Email", placeholder="e.g., U00001")
    status_q = c3.selectbox("Order Status", ["All"] + opts["order_statuses"])
    limit_q = c4.number_input("Max Rows", min_value=10, max_value=500, value=100, step=10)

    d1, d2 = st.columns(2)
    start_from = d1.text_input("Start Date From (optional)", placeholder="2026-01-01 00:00:00")
    start_to = d2.text_input("Start Date To (optional)", placeholder="2026-12-31 23:59:59")

    orders = analytics.search_orders(
        db_path,
        order_id=order_q,
        user_query=user_q,
        status=status_q,
        start_from=start_from,
        start_to=start_to,
        limit=int(limit_q),
    )
    st.write(f"Matched **{len(orders)}** order(s).")
    st.dataframe(orders, use_container_width=True, hide_index=True)

    if orders:
        st.subheader("Inspect Single Order")
        selected_id = st.selectbox("Choose Order ID for full audit trail", [o["order_id"] for o in orders])
        details = analytics.get_order_details(db_path, selected_id)
        if details:
            o = details["order"]
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Status", o["status"])
            m2.metric("Rental Amount", f"{o['total_rental_amount']:.2f}")
            m3.metric("Late Fee", f"{o['late_fee']:.2f}")
            m4.metric("Damage Amount", f"{o['damage_amount']:.2f}")

            t1, t2, t3, t4 = st.tabs(["Items & Deposit", "Ledger Entries", "Inspections", "Damage Claims"])
            with t1:
                st.write("**Order Items**")
                st.dataframe(details["items"], use_container_width=True, hide_index=True)
                st.write("**Deposit Hold**")
                if details["deposit"]:
                    st.dataframe([details["deposit"]], use_container_width=True, hide_index=True)
                else:
                    st.info("No deposit hold record.")
            with t2:
                st.dataframe(details["ledger"], use_container_width=True, hide_index=True)
            with t3:
                st.dataframe(details["inspections"], use_container_width=True, hide_index=True)
            with t4:
                if details["claims"]:
                    st.dataframe(details["claims"], use_container_width=True, hide_index=True)
                else:
                    st.info("No damage claims for this order.")


def render_reports_page(db_path):
    st.header("4. Management Reports & Query Performance")
    st.caption("Backed by SQL JOIN / GROUP BY queries in `src/analytics.py` and benchmarks from `evaluation.py`.")

    t_pop, t_over, t_dep, t_perf = st.tabs(
        ["Popular Models", "Overdue Orders", "Deposit & Credit Stats", "Index Performance"]
    )

    with t_pop:
        pop = analytics.query_popular_models(db_path, limit=15)
        st.subheader("Top 15 Camera Models by Rental Volume")
        st.dataframe(pop, use_container_width=True, hide_index=True)
        chart_data = {f"{r['brand']} {r['model_name']}": r["rental_count"] for r in pop[:10]}
        st.bar_chart(chart_data)

    with t_over:
        st.subheader("Overdue Summary (`v_overdue_orders` JOIN `rental_orders`)")
        over_sum = analytics.query_overdue_summary(db_path)
        st.dataframe(over_sum, use_container_width=True, hide_index=True)
        st.subheader("Top 50 Overdue Orders")
        over_rows = analytics.query_overdue_orders(db_path, limit=50)
        st.dataframe(over_rows, use_container_width=True, hide_index=True)

    with t_dep:
        st.subheader("Deposit Holds by Status")
        dep_status = analytics.query_deposit_by_status(db_path)
        st.dataframe(dep_status, use_container_width=True, hide_index=True)
        st.info(
            "Data note (from M2 audit): All 891 historical `HELD` records in the synthetic dataset carry "
            "`released_amount = held_amount`. Figures reflect the unmodified dataset."
        )

        st.subheader("Credit-Based Deposit Reduction by Tier")
        dep_tier = analytics.query_deposit_by_credit_tier(db_path)
        st.dataframe(dep_tier, use_container_width=True, hide_index=True)

    with t_perf:
        st.subheader("Query Performance: Without vs. With M1 Secondary Indexes")
        if EVAL_SUMMARY_PATH.exists():
            summary = json.loads(EVAL_SUMMARY_PATH.read_text(encoding="utf-8"))
            st.write(
                f"Benchmark runs: **{summary['benchmark_runs']}** warm runs per query "
                f"(generated {summary['generated_at']})."
            )
            st.dataframe(summary["index_benchmark"], use_container_width=True, hide_index=True)
            st.subheader("5x Scale-Up Check (25,000 Orders)")
            st.dataframe(summary["scalability_5x"], use_container_width=True, hide_index=True)
        else:
            st.info("Run `python3 evaluation.py` first to generate `results/evaluation_summary.json`.")


def main():
    st.set_page_config(
        page_title="DSC5003 Camera Rental Management",
        layout="wide",
    )

    source_db = find_source_db()
    if source_db is None:
        st.error("Could not find `camera_rental_imported.db`. Place it in `DSC5003_M4/data/` or parent folder.")
        st.stop()

    with st.sidebar:
        st.title("Camera Rental App")
        st.caption("DSC5003 Track 1 · M4 UI & Evaluation")
        page = st.radio(
            "Navigation",
            [
                "1. Camera Catalog",
                "2. Order / Checkout / Return",
                "3. Order Search",
                "4. Management Reports",
            ],
        )
        st.markdown("---")
        st.caption("Safe Working Database")
        working_db = ensure_working_db(source_db, reset=False)
        st.code(working_db.name, language="text")
        if st.button("Reset Working DB to Original"):
            ensure_working_db(source_db, reset=True)
            st.success("Working database reset from `camera_rental_imported.db`.")
            st.rerun()

    if page.startswith("1."):
        render_catalog_page(working_db)
    elif page.startswith("2."):
        render_workflow_page(working_db)
    elif page.startswith("3."):
        render_search_page(working_db)
    else:
        render_reports_page(working_db)


if __name__ == "__main__":
    main()
