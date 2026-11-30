#!/usr/bin/env python3
"""M2: safely rebuild the teaching camera-rental SQLite database from 13 CSVs.

Python standard library only. Never runs the destructive DROP statements in the
provided schema against an existing database; all operations occur in a new
private temporary SQLite file and the output is installed only after validation.
"""

import argparse
import csv
import json
import os
from pathlib import Path
import sqlite3
import tempfile

ROOT = Path(__file__).resolve().parent.parent
EXPECTED_TABLES = 13
EXPECTED_VIEWS = 2


def qident(s):
    return '"' + s.replace('"', '""') + '"'


def topo_tables(con):
    """Infer import order from actual SQLite foreign keys, not guessed file order."""
    names = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    deps = {t: {r[2] for r in con.execute(f'PRAGMA foreign_key_list({qident(t)})')} for t in names}
    for t in names:
        if not deps[t] <= set(names):
            raise ValueError(f'{t} references a missing table: {deps[t] - set(names)}')
    ordered, remaining = [], set(names)
    while remaining:
        ready = sorted(t for t in remaining if deps[t] <= set(ordered))
        if not ready:
            raise ValueError(f'Foreign key cycle / unresolved dependency: {sorted(remaining)}')
        ordered.extend(ready)
        remaining.difference_update(ready)
    return ordered


def load_table(con, table, csv_file):
    if not csv_file.is_file():
        raise FileNotFoundError(f'Missing required CSV: {csv_file}')
    columns = [r[1] for r in con.execute(f'PRAGMA table_info({qident(table)})')]
    infos = {r[1]: r for r in con.execute(f'PRAGMA table_info({qident(table)})')}
    with csv_file.open(encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != columns:
            raise ValueError(f'{csv_file.name}: headers differ from schema. CSV={reader.fieldnames}; schema={columns}')
        sql = f'INSERT INTO {qident(table)} ({", ".join(qident(c) for c in columns)}) VALUES ({", ".join("?" for _ in columns)})'
        batch, count = [], 0
        for line_number, row in enumerate(reader, start=2):
            if None in row:
                raise ValueError(f'{csv_file.name}:{line_number} has extra CSV columns')
            values = []
            for name in columns:
                value = row[name]
                if value is None or value == '':
                    if infos[name][3] or infos[name][5]:
                        raise ValueError(f'{csv_file.name}:{line_number} has blank mandatory {name}')
                    values.append(None)
                else:
                    values.append(value)  # SQLite applies column affinity; no lossy float conversion
            batch.append(tuple(values))
            if len(batch) >= 1000:
                try:
                    con.executemany(sql, batch)
                except sqlite3.DatabaseError as exc:
                    raise ValueError(f'{csv_file.name}: failed near line {line_number}: {exc}') from exc
                count += len(batch)
                batch.clear()
        if batch:
            try:
                con.executemany(sql, batch)
            except sqlite3.DatabaseError as exc:
                raise ValueError(f'{csv_file.name}: failed near end of file: {exc}') from exc
            count += len(batch)
    return count


def build(schema_path, csv_dir, destination, replace=False):
    schema_path, csv_dir, destination = map(lambda p: Path(p).resolve(), (schema_path, csv_dir, destination))
    if not schema_path.is_file():
        raise FileNotFoundError(f'Missing schema: {schema_path}')
    if not csv_dir.is_dir():
        raise NotADirectoryError(f'Missing CSV folder: {csv_dir}')
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() and not replace:
        raise FileExistsError(f'Output already exists: {destination} (use --replace to explicitly regenerate)')
    fd, temp_name = tempfile.mkstemp(prefix='.m2_import_', suffix='.db', dir=destination.parent)
    os.close(fd)
    tmp_path = Path(temp_name)
    con = None
    try:
        con = sqlite3.connect(tmp_path, isolation_level=None)
        con.execute('PRAGMA foreign_keys = ON')
        # Source script contains DROP TABLE statements; applying to NEW temp file ONLY.
        con.executescript(schema_path.read_text(encoding='utf-8-sig'))
        if con.execute('PRAGMA foreign_keys').fetchone()[0] != 1:
            raise RuntimeError('SQLite foreign-key enforcement not enabled')
        order = topo_tables(con)
        view_count = con.execute("SELECT count(*) FROM sqlite_master WHERE type='view'").fetchone()[0]
        if len(order) != EXPECTED_TABLES or view_count != EXPECTED_VIEWS:
            raise ValueError(f'Unexpected schema: {len(order)} tables / {view_count} views')
        files = {f.stem for f in csv_dir.glob('*.csv')}
        if files != set(order):
            raise ValueError(f'CSV/table mismatch: missing={sorted(set(order)-files)} extra={sorted(files-set(order))}')
        counts = {}
        con.execute('BEGIN IMMEDIATE')
        try:
            for table in order:
                counts[table] = load_table(con, table, csv_dir / f'{table}.csv')
            fk_problems = con.execute('PRAGMA foreign_key_check').fetchall()
            if fk_problems:
                raise RuntimeError(f'Foreign key check failed ({len(fk_problems)} rows); first={fk_problems[:5]}')
            con.execute('COMMIT')
        except Exception:
            con.execute('ROLLBACK')
            raise
        status = con.execute('PRAGMA integrity_check').fetchone()[0]
        if status != 'ok':
            raise RuntimeError(f'SQLite integrity check failed: {status}')
        for t, n in counts.items():
            actual = con.execute(f'SELECT count(*) FROM {qident(t)}').fetchone()[0]
            if actual != n:
                raise RuntimeError(f'Count mismatch after insert: {t}: {n} vs {actual}')
        # Validate both views can be queried, but never materialize large view results.
        for view in ('v_deposit_quote', 'v_overdue_orders'):
            con.execute(f'SELECT * FROM {qident(view)} LIMIT 1').fetchall()
        con.close()
        con = None
        # Ensures unexpected existing file cannot be overwritten without explicit permission.
        if destination.exists() and not replace:
            raise FileExistsError(f'Output appeared during import: {destination}')
        os.replace(tmp_path, destination)
        return {'output': str(destination), 'tables': len(order), 'views': view_count,
                'row_count_total': sum(counts.values()), 'counts': dict(sorted(counts.items())),
                'foreign_key_violations': 0, 'integrity_check': status, 'order': order}
    finally:
        if con is not None:
            con.close()
        tmp_path.unlink(missing_ok=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--schema', type=Path, default=ROOT / 'database/schema_sqlite.sql')
    p.add_argument('--csv-dir', type=Path, default=ROOT / 'data')
    p.add_argument('--output', type=Path, default=ROOT / 'database/camera_rental_rebuilt.db')
    p.add_argument('--replace', action='store_true', help='Explicitly replace the output (the original uploaded DB is never used by default)')
    a = p.parse_args()
    try:
        print(json.dumps(build(a.schema, a.csv_dir, a.output, a.replace), indent=2, ensure_ascii=False))
    except Exception as exc:
        p.exit(1, f'IMPORT FAILED (no partial output installed): {exc}\n')


if __name__ == '__main__':
    main()
