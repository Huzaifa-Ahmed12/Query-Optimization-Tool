"""
The optimizer so far, end to end:
    parse -> logical plan -> rewrite rules -> JOIN ORDER SEARCH -> physical plan with costs

  python -m optimizer.optimize_cli --stats stats.json --sql "SELECT ..."
  python -m optimizer.optimize_cli --stats stats.json --file q.sql --orders
  python -m optimizer.optimize_cli --stats stats.json --file q.sql --analyze --dsn "dbname=optdb user=postgres host=localhost"

  --orders        also list the cost of every left-deep join order
  --alternatives  show the algorithms considered at every node
  --analyze       compare estimated rows with real row counts (needs --dsn)
  --max-dp N      use dynamic programming up to N tables, greedy above (default 8)
"""
import argparse
import sys

from .actuals import ActualCounter, annotate_actuals
from .catalog import Catalog
from .join_order import (JOIN_OPS, MAX_DP_TABLES, JoinOrderPlanner, describe_search,
                         find_join_block, logical_order_text, order_text)
from .logical_plan import build_logical_plan
from .parser import SQLValidationError, UnsupportedSQLError, parse_sql
from .physical_plan import PhysicalPlanner, fmt_cost
from .rewrite_rules import rewrite


def main() -> None:
    ap = argparse.ArgumentParser(description="Mini query optimizer - join order search")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--sql", help="SQL text")
    src.add_argument("--file", help="path to a .sql file")
    ap.add_argument("--stats", help="stats.json created by optimizer.collect_stats")
    ap.add_argument("--dsn", help="PostgreSQL connection string (needed for --analyze)")
    ap.add_argument("--orders", action="store_true", help="list the cost of every left-deep join order")
    ap.add_argument("--alternatives", action="store_true", help="show the algorithms that were considered")
    ap.add_argument("--analyze", action="store_true", help="compare estimates with real row counts")
    ap.add_argument("--max-dp", type=int, default=MAX_DP_TABLES, help="largest query solved with dynamic programming")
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

    rewritten, _ = rewrite(build_logical_plan(query), catalog)

    fixed = PhysicalPlanner(catalog).plan(rewritten)          # join order exactly as written
    planner = JoinOrderPlanner(catalog, max_dp_tables=args.max_dp)
    best = planner.plan(rewritten)                            # join order chosen by the search

    if args.analyze:
        counter = ActualCounter(args.dsn)
        annotate_actuals(best, counter)
        counter.close()

    block = find_join_block(rewritten)
    print("JOIN ORDER AS WRITTEN IN THE QUERY")
    print("=" * 78)
    if block is None:
        print("(one table - nothing to reorder)")
    else:
        print(f"order : {logical_order_text(block)}")
    print(f"cost  : {fmt_cost(fixed.cost)}")
    print()
    print("JOIN ORDER CHOSEN BY THE OPTIMIZER")
    print("=" * 78)
    if block is not None:
        top_join = next(n for n in best.walk() if n.op in JOIN_OPS)
        print(f"order : {order_text(top_join)}   (first = outer / probe side)")
    for s in planner.searches:
        print(describe_search(s))
    print()
    print("PHYSICAL PLAN  (rows = estimated rows, cost in PostgreSQL-like units)")
    print("-" * 78)
    print(best.pretty(show_alternatives=args.alternatives))
    print()
    print(f"Cost with the join order as written : {fmt_cost(fixed.cost)}")
    print(f"Cost with the chosen join order     : {fmt_cost(best.cost)}")
    if best.cost > 0:
        ratio = fixed.cost / best.cost
        shown = f"{ratio:,.1f}" if ratio < 1e9 else f"{ratio:.1e}"
        print(f"Join ordering made it {shown}x cheaper (estimated)")

    if args.orders:
        print()
        print("ALL LEFT-DEEP JOIN ORDERS WITHOUT CROSS PRODUCTS  (cheapest first)")
        print("-" * 78)
        for text, cost in planner.left_deep_costs(rewritten):
            print(f"  {fmt_cost(cost):>14}   {text}")
    for w in query.warnings:
        print(f"\nWARNING: {w}")


if __name__ == "__main__":
    main()