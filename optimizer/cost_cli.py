"""
Estimate rows and cost of a query: parse -> logical plan -> rewrite -> physical plan.

  python -m optimizer.cost_cli --stats stats.json --sql "SELECT ..."
  python -m optimizer.cost_cli --stats stats.json --file q.sql --alternatives
  python -m optimizer.cost_cli --stats stats.json --file q.sql --analyze --dsn "dbname=optdb user=postgres host=localhost"

  --alternatives   also list every algorithm that was considered at each node, with its cost
  --analyze        run COUNT(*) queries on PostgreSQL and show ACTUAL rows next to the estimates
"""
import argparse
import sys

from .actuals import ActualCounter, annotate_actuals
from .catalog import Catalog
from .logical_plan import build_logical_plan
from .parser import SQLValidationError, UnsupportedSQLError, parse_sql
from .physical_plan import PhysicalPlanner, fmt_cost
from .rewrite_rules import rewrite


def main() -> None:
    ap = argparse.ArgumentParser(description="Mini query optimizer - cardinality and cost")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--sql", help="SQL text")
    src.add_argument("--file", help="path to a .sql file")
    ap.add_argument("--stats", help="stats.json created by optimizer.collect_stats")
    ap.add_argument("--dsn", help="PostgreSQL connection string (needed for --analyze)")
    ap.add_argument("--alternatives", action="store_true", help="show the algorithms that were considered")
    ap.add_argument("--analyze", action="store_true", help="compare estimates with real row counts")
    args = ap.parse_args()

    if args.stats:
        catalog = Catalog.load(args.stats)
    elif args.dsn:
        catalog = Catalog.from_postgres(args.dsn, with_stats=True)
    else:
        ap.error("give --stats (recommended) or --dsn")
    if args.analyze and not args.dsn:
        ap.error("--analyze needs --dsn")

    sql = args.sql if args.sql else open(args.file, encoding="utf-8").read()
    try:
        query = parse_sql(sql, catalog)
    except (SQLValidationError, UnsupportedSQLError) as e:
        print(f"{type(e).__name__}: {e}")
        sys.exit(1)

    naive = build_logical_plan(query)
    rewritten, _ = rewrite(naive, catalog)
    planner = PhysicalPlanner(catalog)
    naive_cost = planner.plan(naive).cost
    physical = planner.plan(rewritten)

    if args.analyze:
        counter = ActualCounter(args.dsn)
        annotate_actuals(physical, counter)
        counter.close()

    print("PHYSICAL PLAN  (rows = estimated rows, cost in PostgreSQL-like units)")
    print("=" * 78)
    print(physical.pretty(show_alternatives=args.alternatives))
    print()
    print(f"Estimated cost of the rewritten plan : {fmt_cost(physical.cost)}")
    print(f"Estimated cost of the NAIVE plan     : {fmt_cost(naive_cost)}")
    if physical.cost > 0:
        ratio = naive_cost / physical.cost
        shown = f"{ratio:,.0f}" if ratio < 1e9 else f"{ratio:.1e}"
        print(f"Rewriting made it about {shown}x cheaper (estimated)")
    for w in query.warnings:
        print(f"\nWARNING: {w}")


if __name__ == "__main__":
    main()