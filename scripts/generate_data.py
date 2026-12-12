"""
Fill the optdb tables with realistic, SKEWED fake data.

Why skewed? In real databases values are not evenly spread (some cities have
many more customers, some products sell far more). Skew is what makes
statistics and cost estimation interesting.

Usage (from the project root):
    python scripts/generate_data.py --dsn "dbname=optdb user=postgres host=localhost port=5432"
    python scripts/generate_data.py --dsn "..." --scale 0.1      # 10% size, quick test
Password: put it in the dsn, or set the PGPASSWORD environment variable.
"""
import argparse
import io
import time

import numpy as np
import psycopg2

CITIES = ["Lahore", "Karachi", "Islamabad", "Rawalpindi", "Faisalabad", "Multan",
          "Peshawar", "Quetta", "Hyderabad", "Sialkot", "Gujranwala", "Bahawalpur",
          "Sargodha", "Sukkur", "Larkana", "Mardan", "Abbottabad", "Gujrat",
          "Sahiwal", "Jhelum"]
CATEGORIES = ["Electronics", "Clothing", "Home", "Books", "Sports", "Toys",
              "Beauty", "Grocery", "Automotive", "Garden"]


def zipf_weights(n: int) -> np.ndarray:
    """Weights 1, 1/2, 1/3 ... normalised: first value is the most common."""
    w = 1.0 / np.arange(1, n + 1)
    return w / w.sum()


def skewed_ids(rng, how_many: int, max_id: int, power: float) -> np.ndarray:
    """Random ids in 1..max_id where small ids are picked much more often."""
    return (rng.random(how_many) ** power * max_id).astype(np.int64) + 1


def copy_rows(cur, table: str, columns: str, lines) -> None:
    buf = io.StringIO("\n".join(lines) + "\n")
    cur.copy_expert(f"COPY {table} ({columns}) FROM STDIN WITH (FORMAT csv)", buf)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dsn", required=True)
    ap.add_argument("--scale", type=float, default=1.0, help="1.0 = 100k customers, 500k orders, 1.5M items")
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    n_cust = int(100_000 * args.scale)
    n_prod = max(int(5_000 * args.scale), 10)
    n_ord = int(500_000 * args.scale)
    rng = np.random.default_rng(args.seed)
    t0 = time.time()

    conn = psycopg2.connect(args.dsn)
    cur = conn.cursor()
    cur.execute("TRUNCATE order_items, orders, products, customers RESTART IDENTITY CASCADE")

    # ---- customers ---------------------------------------------------------
    cities = rng.choice(CITIES, n_cust, p=zipf_weights(len(CITIES)))
    signup = (np.datetime64("2018-01-01") + rng.integers(0, 2557, n_cust).astype("timedelta64[D]")).astype(str)
    copy_rows(cur, "customers", "name, city, signup_date",
              (f"Customer {i},{c},{d}" for i, (c, d) in enumerate(zip(cities.tolist(), signup.tolist()), 1)))
    print(f"customers   {n_cust:>9,}  ({time.time()-t0:.1f}s)")

    # ---- products ----------------------------------------------------------
    cats = rng.choice(CATEGORIES, n_prod, p=zipf_weights(len(CATEGORIES)))
    prices = np.round(rng.lognormal(3.5, 0.8, n_prod) + 1, 2)
    copy_rows(cur, "products", "name, category, price",
              (f"Product {i},{c},{p}" for i, (c, p) in enumerate(zip(cats.tolist(), prices.tolist()), 1)))
    print(f"products    {n_prod:>9,}  ({time.time()-t0:.1f}s)")

    # ---- orders (total is filled in after the items exist) -------------------
    cust_ids = skewed_ids(rng, n_ord, n_cust, power=3.0)      # a few customers order a LOT
    odates = (np.datetime64("2022-01-01") + rng.integers(0, 1096, n_ord).astype("timedelta64[D]")).astype(str)
    copy_rows(cur, "orders", "customer_id, order_date, total",
              (f"{c},{d},0" for c, d in zip(cust_ids.tolist(), odates.tolist())))
    print(f"orders      {n_ord:>9,}  ({time.time()-t0:.1f}s)")

    # ---- order_items: 1 to 5 items per order ----------------------------------
    per_order = rng.integers(1, 6, n_ord)
    order_ids = np.repeat(np.arange(1, n_ord + 1), per_order)
    n_items = len(order_ids)
    prod_ids = skewed_ids(rng, n_items, n_prod, power=2.0)    # bestsellers exist
    qty = rng.integers(1, 6, n_items)
    unit_price = prices[prod_ids - 1]
    copy_rows(cur, "order_items", "order_id, product_id, quantity, unit_price",
              (f"{o},{p},{q},{u}" for o, p, q, u in
               zip(order_ids.tolist(), prod_ids.tolist(), qty.tolist(), unit_price.tolist())))
    print(f"order_items {n_items:>9,}  ({time.time()-t0:.1f}s)")

    # ---- make orders.total consistent with the items -----------------------------
    cur.execute("""
        UPDATE orders o SET total = s.t
        FROM (SELECT order_id, SUM(quantity * unit_price) AS t
              FROM order_items GROUP BY order_id) s
        WHERE s.order_id = o.id
    """)
    conn.commit()

    # ANALYZE lets PostgreSQL build ITS statistics (we compare against them later)
    conn.autocommit = True
    cur.execute("ANALYZE")
    conn.close()
    print(f"done in {time.time()-t0:.1f}s")


if __name__ == "__main__":
    main()