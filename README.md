# DSC5003 — Camera Rental Management System

**Course:** DSC5003 — Storing and Retrieving Data  
**Project track:** Track 1 — Database Application Development

## 1. Overview

This project implements a database-centered camera rental management application for rental staff and managers. It supports camera inventory and date-range availability, rental booking, credit-based deposit quotations, checkout, return inspections, late fees, damage charges, deposit settlement, and management reporting.

The application uses Streamlit for the user interface, Python for business logic and analytical queries, and SQLite for persistent relational storage. Deposits and ledger entries are simulated; no real payment service is connected. The supplied CSV files contain synthetic teaching data, not real customer transactions.

## 2. Technology and requirements

- Python 3.10 or later
- SQLite, accessed through Python's standard-library `sqlite3` module
- Streamlit (version 1.35.0 or later, as specified in `requirements.txt`)
- Python `unittest` for automated tests

No separate database server is required.

## 3. Repository structure

```text
Application/
├── app.py                         # Streamlit interface
├── demo.py                        # Command-line rental workflow demonstration
├── evaluation.py                  # SQL analytics and performance evaluation
├── requirements.txt               # Python dependencies
├── database/
│   └── schema_sqlite.sql           # Tables, constraints, indexes and views
├── data/
│   ├── *.csv                      # 13 synthetic source datasets
│   └── camera_rental_imported.db   # Supplied baseline database
├── scripts/
│   └── import_data.py              # Reproducible CSV-to-SQLite import
├── src/
│   ├── __init__.py
│   ├── rental_service.py           # Transactional rental business logic
│   └── analytics.py                # Catalog, search and reporting queries
├── tests/
│   ├── test_rental_service.py
│   └── test_ui_and_evaluation.py
├── results/                       # Evaluation CSV and JSON outputs
└── charts/                        # Evaluation SVG charts
Diagrams/                          # System architecture and rental workflow
Test_Evidence/                     # Verification notes and screenshots
```

## 4. Installation and quick start

Download or clone the repository, extract the archive if necessary, and open a terminal in the `Application` directory (the directory containing `app.py`). If starting at the repository root:

```bash
cd Application
```

Check Python and install the dependency:

```bash
python --version
python -m pip install -r requirements.txt
```

On systems where Python 3 is invoked as `python3`, substitute `python3` for `python` in these commands.

Start the application:

```bash
python -m streamlit run app.py
```

Open the local URL printed by Streamlit (normally `http://localhost:8501`). The sidebar provides four sections:

1. **Camera Catalog:** inventory browsing, filtering and date-range availability.
2. **Order / Checkout / Return:** rental creation, deposit quotation, checkout and return settlement.
3. **Order Search:** order details, items, deposits, ledger entries, inspections and damage claims.
4. **Management Reports:** popular models, overdue rentals, deposits and performance results.

The UI copies the baseline database to `data/working_camera_rental.db` and writes to that working copy. The sidebar's **Reset Working DB to Original** button discards working-copy changes and recreates it from the baseline. The supplied baseline is not modified by ordinary UI operations.

## 5. Database design and data import

The schema contains 13 business tables and two views (`v_deposit_quote` and `v_overdue_orders`). It models users, credit accounts and rules, camera models and units, rental orders and items, deposit holds, inspections, damage claims, ledger entries, maintenance records and credit events.

The source dataset contains 1,000 users, 30 camera models, 200 physical camera units and 5,000 rental orders, with 41,228 rows across all 13 tables.

To rebuild a separate database from the CSV files:

```bash
python scripts/import_data.py --output database/camera_rental_rebuilt.db
```

The import script derives the table loading order from foreign-key dependencies and validates the completed database before installing the output file. An existing output is protected unless `--replace` is explicitly provided. Use `--replace` only when intentionally regenerating a disposable copy.

Expected import summary for the supplied data: 13 tables, 2 views, 41,228 rows, zero foreign-key violations and `integrity_check: ok`. These checks establish structural integrity, not the absence of every possible business-data anomaly.

The application and tests use `data/camera_rental_imported.db` by default. The separate rebuilt database is useful for verifying reproducibility; creating it does not automatically switch the application to it.

## 6. Demonstration and automated testing

Run the command-line workflow:

```bash
python demo.py
```

The demonstration uses a temporary database copy and covers availability, deposit quotation, booking, duplicate-booking rejection, checkout, return, late and damage fees, and settlement ledger entries.

Run the included automated tests:

```bash
python -m unittest discover -s tests -v
```

The current handoff contains 23 tests covering rental transactions, concurrency, rollback, credit rules, settlement, catalog and order queries, management analytics and evaluation artifacts. The tests use temporary database copies for writes. They do not substitute for a manual browser-based interface check.

## 7. Evaluation and results

Run the performance evaluation:

```bash
python evaluation.py
```

Optionally specify a database and number of timed runs:

```bash
python evaluation.py --db database/camera_rental_rebuilt.db --runs 200
```

The evaluation executes management SQL queries, compares indexed and non-indexed query plans and timings, and performs a five-times-scale benchmark (5,000 to 25,000 orders). It writes CSV/JSON/Markdown results to `results/` and SVG charts to `charts/`. Re-running evaluation replaces generated outputs; timing values depend on the machine and environment.


