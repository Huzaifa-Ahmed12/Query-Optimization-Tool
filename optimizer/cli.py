"""
Command line tool.

  python -m optimizer.cli --demo --sql "SELECT ..."
  python -m optimizer.cli --stats stats.json --sql "SELECT ..."
  python -m optimizer.cli --dsn "dbname=optdb user=postgres password=YOURPASS host=localhost" --file query.sql
"""
import argparse
import sys

from .catalog import Catalog, demo_catalog
from .parser import SQLValidationError, UnsupportedSQLError, parse_sql


def main() -> None:
    ap = argparse.ArgumentParser(description="Mini query optimizer - parser stage")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--sql", help="SQL text")
    src.add_argument("--file", help="path to a .sql file")
    ap.add_argument("--dsn", help="PostgreSQL connection string (reads schema from the real DB)")
    ap.add_argument("--stats", help="load the catalog from a stats.json file (no DB needed)")
    ap.add_argument("--demo", action="store_true", help="use built-in demo schema, no DB needed")
    args = ap.parse_args()

    if args.dsn:
        catalog = Catalog.from_postgres(args.dsn)
    elif args.stats:
        catalog = Catalog.load(args.stats)
    elif args.demo:
        catalog = demo_catalog()
    else:
        ap.error("give --dsn, --stats or --demo")

    sql = args.sql if args.sql else open(args.file, encoding="utf-8").read()
    try:
        query = parse_sql(sql, catalog)
    except (SQLValidationError, UnsupportedSQLError) as e:
        print(f"{type(e).__name__}: {e}")
        sys.exit(1)
    print(query.pretty())
    print("\nColumns needed per table (for projection pushdown later):")
    for alias, cols in query.required_columns().items():
        print(f"  {alias}: {sorted(cols)}")


if __name__ == "__main__":
    main()