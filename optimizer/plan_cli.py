"""
Show the naive logical plan and what every rewrite rule does to it.

  python -m optimizer.plan_cli --demo --sql "SELECT ..."
  python -m optimizer.plan_cli --stats stats.json --file query.sql
"""
import argparse
import sys

from .catalog import Catalog, demo_catalog
from .logical_plan import build_logical_plan
from .parser import SQLValidationError, UnsupportedSQLError, parse_sql
from .rewrite_rules import rewrite


def main() -> None:
    ap = argparse.ArgumentParser(description="Mini query optimizer - logical plan and rewrite rules")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--sql", help="SQL text")
    src.add_argument("--file", help="path to a .sql file")
    ap.add_argument("--dsn", help="PostgreSQL connection string")
    ap.add_argument("--stats", help="load the catalog from a stats.json file")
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

    naive = build_logical_plan(query)
    final, steps = rewrite(naive, catalog)

    print("NAIVE PLAN (every table cross-joined, one big filter on top)")
    print("=" * 70)
    print(naive.pretty())
    for number, step in enumerate(steps, 1):
        print(f"\nRULE {number}: {step.rule}")
        print("-" * 70)
        print(step.description)
        if step.changed:
            print("\nPlan after this rule:")
            print(step.after.pretty())
        else:
            print("\n(this rule did not change the plan)")
    print("\nFINAL REWRITTEN PLAN")
    print("=" * 70)
    print(final.pretty())
    for w in query.warnings:
        print(f"\nWARNING: {w}")


if __name__ == "__main__":
    main()