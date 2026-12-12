"""
Benchmark: run the naive plan, the plan with the join order as written, the optimized plan and
PostgreSQL's own plan on the real database and compare the actual running times.

  python -m optimizer.benchmark_cli --stats stats.json --dsn "dbname=optdb user=postgres host=localhost" --sql "SELECT ..."
  python -m optimizer.benchmark_cli --stats stats.json --dsn "..." --file q.sql --repeats 5 --out bench.json

  --repeats N        timed runs per version (default 3, after one warm-up run)
  --timeout S        time limit per run in seconds (default 60)
  --naive-timeout S  time limit for the naive version (default 15)
  --no-naive         skip the naive version
  --parallel         allow PostgreSQL parallel workers (off by default)
  --show-sql         print the SQL that is run for every version
  --out FILE         save everything (SQL, times, costs) as JSON for the report
"""
import argparse
import sys

from .benchmark import (build_variants, format_report, markdown_table, run_benchmark, to_json)
from .catalog import Catalog
from .join_order import MAX_DP_TABLES
from .parser import SQLValidationError, UnsupportedSQLError, parse_sql


def server_version(dsn: str) -> str:
    import psycopg2
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute("SHOW server_version")
            return "PostgreSQL " + cur.fetchone()[0].split()[0]
    finally:
        conn.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="Mini query optimizer - benchmark")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--sql", help="SQL text")
    src.add_argument("--file", help="path to a .sql file")
    ap.add_argument("--dsn", required=True, help="PostgreSQL connection string")
    ap.add_argument("--stats", help="stats.json created by optimizer.collect_stats (default: read from the database)")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--naive-timeout", type=float, default=15.0)
    ap.add_argument("--no-naive", action="store_true")
    ap.add_argument("--parallel", action="store_true")
    ap.add_argument("--show-sql", action="store_true")
    ap.add_argument("--out", help="save the results as JSON")
    ap.add_argument("--max-dp", type=int, default=MAX_DP_TABLES)
    args = ap.parse_args()
    if args.repeats < 1:
        ap.error("--repeats must be at least 1")

    catalog = Catalog.load(args.stats) if args.stats else Catalog.from_postgres(args.dsn, with_stats=True)
    sql = args.sql if args.sql else open(args.file, encoding="utf-8").read()
    try:
        query = parse_sql(sql, catalog)
    except (SQLValidationError, UnsupportedSQLError) as e:
        print(f"{type(e).__name__}: {e}")
        sys.exit(1)

    variants = build_variants(query, catalog, args.timeout, args.naive_timeout,
                              include_naive=not args.no_naive, max_dp_tables=args.max_dp)
    if args.show_sql:
        for v in variants:
            print(f"--- {v.title}" + (f"   [SET {', '.join(f'{k} = {x}' for k, x in v.settings.items())}]" if v.settings else ""))
            print(v.sql)
            print()

    def progress(v):
        limit = f"up to {v.timeout:g} s per run"
        print(f"running: {v.title}  ({limit}) ...", flush=True)

    outcomes = run_benchmark(args.dsn, variants, args.repeats, True, args.parallel, progress)
    server = server_version(args.dsn)
    print()
    print(format_report(outcomes, args.repeats, args.parallel, server))
    print()
    print("Markdown table for your report:")
    print(markdown_table(outcomes))
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(to_json(outcomes, query.sql, args.repeats, args.parallel, server))
        print(f"\nSaved to {args.out}")
    for w in query.warnings:
        print(f"\nWARNING: {w}")


if __name__ == "__main__":
    main()