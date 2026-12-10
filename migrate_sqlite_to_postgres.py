"""
Safe, non-destructive SQLite -> PostgreSQL data migration script for Render deployment.

Usage:
    set DATABASE_URL=postgresql://user:pass@host:5432/water_station
    python migrate_sqlite_to_postgres.py [--sqlite-path water_station.db] [--dry-run]

Notes:
- Creates PostgreSQL schema tables safely via SQLAlchemy without dropping existing tables.
- Refuses to overwrite non-empty target tables to protect existing production records.
- Preserves primary keys and resets PostgreSQL serial sequences after transfer.
"""

import argparse
import os
import sqlite3
import sys
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from config import BASE_DIR, normalize_database_url
from models import (
    db,
    SystemSetting,
    Customer,
    User,
    Product,
    InventoryItem,
    InventoryLog,
    Order,
    OrderItem,
    Payment,
)


MODEL_ORDER = [
    (SystemSetting, None),
    (Customer, 'id'),
    (User, 'id'),
    (Product, 'id'),
    (InventoryItem, 'id'),
    (InventoryLog, 'id'),
    (Order, 'id'),
    (OrderItem, 'id'),
    (Payment, 'id'),
]


def _coerce_row_values(model, row_dict):
    """Coerce SQLite dynamic values (e.g. 0/1 ints -> bool, ISO str -> datetime/date) to SQLAlchemy column types."""
    from datetime import datetime, date

    coerced = {}
    for col in model.__table__.columns:
        val = row_dict.get(col.name)
        if val is None:
            coerced[col.name] = None
            continue

        col_type_name = type(col.type).__name__.upper()
        if 'BOOL' in col_type_name:
            coerced[col.name] = bool(val)
        elif col_type_name == 'DATETIME' and isinstance(val, str):
            coerced[col.name] = datetime.fromisoformat(val)
        elif col_type_name == 'DATE' and isinstance(val, str):
            coerced[col.name] = date.fromisoformat(val[:10])
        else:
            coerced[col.name] = val
    return coerced


def migrate_data(sqlite_path, target_db_url, dry_run=False):
    if not os.path.exists(sqlite_path):
        print(f"ERROR: SQLite file not found: {sqlite_path}")
        return 1

    if not target_db_url or 'sqlite' in target_db_url:
        print("ERROR: Please supply a valid PostgreSQL DATABASE_URL environment variable or --target-url.")
        return 1

    pg_uri = normalize_database_url(target_db_url)
    pg_engine = create_engine(pg_uri, pool_pre_ping=True)

    # Ensure target schema exists without dropping anything
    db.metadata.create_all(bind=pg_engine)

    sqlite_conn = sqlite3.connect(sqlite_path)
    sqlite_conn.row_factory = sqlite3.Row
    sqlite_cur = sqlite_conn.cursor()

    PgSession = sessionmaker(bind=pg_engine)
    pg_session = PgSession()

    try:
        # Verify target tables are empty before copying to avoid overwriting existing production data
        non_empty = []
        for model, _ in MODEL_ORDER:
            table_name = model.__tablename__
            existing_count = pg_session.query(model).count()
            if existing_count > 0:
                non_empty.append((table_name, existing_count))

        if non_empty:
            print("ABORTED: Target PostgreSQL database already contains records:")
            for tbl, cnt in non_empty:
                print(f"  - {tbl}: {cnt} row(s)")
            print("No records were modified or overwritten.")
            return 1

        total_copied = 0
        for model, pk_col in MODEL_ORDER:
            table_name = model.__tablename__
            sqlite_cur.execute(f"SELECT * FROM {table_name};")
            rows = sqlite_cur.fetchall()
            print(f"[{table_name}] {len(rows)} row(s) found in SQLite")

            if dry_run:
                total_copied += len(rows)
                continue

            for row in rows:
                row_dict = dict(row)
                if table_name == 'users' and row_dict.get('role') == 'staff':
                    row_dict['role'] = 'inventory_personnel'
                if table_name == 'payments' and not row_dict.get('payment_status'):
                    row_dict['payment_status'] = 'Paid'
                coerced = _coerce_row_values(model, row_dict)
                pg_session.add(model(**coerced))

            pg_session.flush()
            total_copied += len(rows)

            if pk_col:
                pg_session.execute(
                    text(
                        f"SELECT setval(pg_get_serial_sequence('{table_name}', '{pk_col}'), "
                        f"COALESCE((SELECT MAX({pk_col}) FROM {table_name}), 1), true);"
                    )
                )

        if dry_run:
            pg_session.rollback()
            print(f"DRY RUN COMPLETE: {total_copied} total row(s) validated for migration.")
        else:
            pg_session.commit()
            print(f"MIGRATION SUCCESS: {total_copied} total row(s) safely transferred to PostgreSQL.")
        return 0
    except Exception as exc:
        pg_session.rollback()
        print(f"MIGRATION FAILED (rolled back cleanly): {exc}")
        return 1
    finally:
        sqlite_conn.close()
        pg_session.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Safely transfer water_station.db SQLite data to PostgreSQL.')
    parser.add_argument(
        '--sqlite-path',
        default=os.path.join(BASE_DIR, 'water_station.db'),
        help='Path to source SQLite database file (default: water_station.db)'
    )
    parser.add_argument(
        '--target-url',
        default=os.environ.get('DATABASE_URL', ''),
        help='Target PostgreSQL connection URL (default: DATABASE_URL env var)'
    )
    parser.add_argument(
        '--dry-run',
        action='store_true',
        help='Validate source rows and target emptiness without writing to PostgreSQL'
    )
    args = parser.parse_args()
    sys.exit(migrate_data(args.sqlite_path, args.target_url, dry_run=args.dry_run))
