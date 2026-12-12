"""
EXPLAIN for the mini optimizer - prints the chosen plan like PostgreSQL's EXPLAIN.

  python -m optimizer.explain_cli --stats stats.json --sql "SELECT ..."
  python -m optimizer.explain_cli --stats stats.json --file q.sql --verbose
  python -m optimizer.explain_cli --stats stats.json --file q.sql --format json
  python -m optimizer.explain_cli --stats stats.json --file q.sql --naive
  python -m optimizer.explain_cli --stats stats.json --file q.sql --analyze --dsn "dbname=optdb user=postgres host=localhost"
  python -m optimizer.explain_cli --stats stats.json --file q.sql --pg --dsn "dbname=optdb user=postgres host=localhost"

  --format json   EXPLAIN (FORMAT JSON) style output
  --verbose       also print the columns ("Output:") of every node
  --naive         also print the plan BEFORE optimization (no rewriting, joins in written order)
  --analyze       add real row counts next to the estimates (needs --dsn)
  --pg            also print PostgreSQL's own EXPLAIN for the same query (needs --dsn)
"""
import argparse
import re
import sys
import time

from .actuals import ActualCounter, annotate_actuals
from .catalog import Catalog
from .explain import explain
from .join_order import MAX_DP_TABLES, JoinOrderPlanner
from .logical_plan import build_logical_plan
from .parser import SQLValidationError, UnsupportedSQLError, parse_sql
from .physical_plan import PhysicalPlanner
from .rewrite_rules import rewrite


def postgres_plan(dsn: str, sql: str):
    """PostgreSQL's own EXPLAIN lines for the query (plan only, the query is not executed)."""
    import psycopg2
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute("EXPLAIN " + sql.strip().rstrip(";"))
            return [row[0] for row in cur.fetchall()]
    finally:
        conn.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="Mini query optimizer - EXPLAIN")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--sql", help="SQL text")
    src.add_argument("--file", help="path to a .sql file")
    ap.add_argument("--stats", help="stats.json created by optimizer.collect_stats")
    ap.add_argument("--dsn", help="PostgreSQL connection string (needed for --analyze and --pg)")
    ap.add_argument("--format", choices=("text", "json"), default="text")
    ap.add_argument("--verbose", action="store_true", help="show the output columns of every node")
    ap.add_argument("--naive", action="store_true", help="also show the plan before optimization")
    ap.add_argument("--analyze", action="store_true", help="add actual row counts (needs --dsn)")
    ap.add_argument("--pg", action="store_true", help="also show PostgreSQL's own plan (needs --dsn)")
    ap.add_argument("--max-dp", type=int, default=MAX_DP_TABLES)
    args = ap.parse_args()

    if args.stats:
        catalog = Catalog.load(args.stats)
    elif args.dsn:
        catalog = Catalog.from_postgres(args.dsn, with_stats=True)
    else:
        ap.error("give --stats (recommended) or --dsn")
    if (args.analyze or args.pg) and not args.dsn:
        ap.error("--analyze and --pg need --dsn")

    sql = args.sql if args.sql else open(args.file, encoding="utf-8").read()
    try:
        query = parse_sql(sql, catalog)
    except (SQLValidationError, UnsupportedSQLError) as e:
        print(f"{type(e).__name__}: {e}")
        sys.exit(1)

    started = time.perf_counter()
    naive_logical = build_logical_plan(query)
    rewritten, _ = rewrite(naive_logical, catalog)
    planner = JoinOrderPlanner(catalog, max_dp_tables=args.max_dp)
    best = planner.plan(rewritten)
    planning_ms = (time.perf_counter() - started) * 1000

    if args.analyze:
        counter = ActualCounter(args.dsn)
        annotate_actuals(best, counter)
        counter.close()

    if args.naive:
        naive = PhysicalPlanner(catalog).plan(naive_logical)
        print("QUERY PLAN BEFORE OPTIMIZATION (no rewriting, joins in the order written)")
        print("-" * 78)
        print(explain(naive, args.format, args.verbose))
        print()

    print("QUERY PLAN")
    print("-" * 78)
    print(explain(best, args.format, args.verbose))
    if args.format == "text":
        print()
        print(f"Planning Time: {planning_ms:.3f} ms")
        for s in planner.searches:
            print(f"Join order search: {s.method}, {s.tables} tables, {s.joins_costed} joins costed")
        for w in query.warnings:
            print(f"WARNING: {w}")

    if args.pg:
        lines = postgres_plan(args.dsn, sql)
        print()
        print("POSTGRESQL'S OWN PLAN FOR THE SAME QUERY")
        print("-" * 78)
        print("\n".join(lines))
        m = re.search(r"cost=[\d.]+\.\.([\d.]+)", lines[0]) if lines else None
        if m:
            print()
            print(f"Total cost - PostgreSQL: {float(m.group(1)):.2f}   mini optimizer: {best.cost:.2f}")
            print("(same units, but PostgreSQL uses sampled statistics and a more detailed cost model, "
                  "so the numbers are close in spirit, not equal)")


if __name__ == "__main__":
    main()