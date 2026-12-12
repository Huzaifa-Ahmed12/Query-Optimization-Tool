"""
Collect statistics from PostgreSQL and save them to a JSON file.

  python -m optimizer.collect_stats --dsn "dbname=optdb user=postgres host=localhost port=5432" --out stats.json
  python -m optimizer.collect_stats --show stats.json        # print a saved file, no DB needed
"""
import argparse
import time

from .catalog import Catalog
from .statistics import format_report


def main() -> None:
    ap = argparse.ArgumentParser(description="Statistics collector (ANALYZE for our optimizer)")
    ap.add_argument("--dsn", help="PostgreSQL connection string")
    ap.add_argument("--out", default="stats.json", help="where to save the statistics")
    ap.add_argument("--show", help="just print an existing stats file")
    args = ap.parse_args()

    if args.show:
        cat = Catalog.load(args.show)
    elif args.dsn:
        t0 = time.time()
        cat = Catalog.from_postgres(args.dsn, with_stats=True)
        cat.save(args.out)
        print(f"Collected statistics in {time.time() - t0:.1f}s and saved to {args.out}")
    else:
        ap.error("give --dsn (collect) or --show FILE (print)")

    print(format_report({t: cat.columns(t) for t in cat.table_names()}, cat.stats, cat.indexes))


if __name__ == "__main__":
    main()