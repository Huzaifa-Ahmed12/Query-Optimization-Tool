"""A catalog with realistic statistics (same numbers as the generated data), no database needed."""
from optimizer.catalog import Catalog
from optimizer.statistics import ColumnStats, IndexInfo, TableStats


def _table(name, rows, pages, cols):
    return TableStats(name, rows, pages, {c.name: c for c in cols})


def stats_catalog(extra_indexes=()):
    tables = {
        "customers": ["id", "name", "city", "signup_date"],
        "products": ["id", "name", "category", "price"],
        "orders": ["id", "customer_id", "order_date", "total"],
        "order_items": ["id", "order_id", "product_id", "quantity", "unit_price"],
    }
    stats = {
        "customers": _table("customers", 100_000, 768, [
            ColumnStats("id", "integer", 100_000, 0, 1, 100_000),
            ColumnStats("name", "character varying", 100_000, 0, "Customer 1", "Customer 99999"),
            ColumnStats("city", "character varying", 20, 0, "Abbottabad", "Sukkur"),
            ColumnStats("signup_date", "date", 2_557, 0, "2018-01-01", "2024-12-31")]),
        "products": _table("products", 5_000, 64, [
            ColumnStats("id", "integer", 5_000, 0, 1, 5_000),
            ColumnStats("name", "character varying", 5_000, 0, "Product 1", "Product 999"),
            ColumnStats("category", "character varying", 10, 0, "Automotive", "Toys"),
            ColumnStats("price", "numeric", 3_816, 0, 2.84, 614.56)]),
        "orders": _table("orders", 500_000, 5_905, [
            ColumnStats("id", "integer", 500_000, 0, 1, 500_000),
            ColumnStats("customer_id", "integer", 92_264, 0, 1, 100_000),
            ColumnStats("order_date", "date", 1_096, 0, "2022-01-01", "2024-12-31"),
            ColumnStats("total", "numeric", 113_640, 0, 2.84, 4302.42)]),
        "order_items": _table("order_items", 1_500_541, 9_584, [
            ColumnStats("id", "integer", 1_500_541, 0, 1, 1_500_541),
            ColumnStats("order_id", "integer", 500_000, 0, 1, 500_000),
            ColumnStats("product_id", "integer", 5_000, 0, 1, 5_000),
            ColumnStats("quantity", "integer", 5, 0, 1, 5),
            ColumnStats("unit_price", "numeric", 3_816, 0, 2.84, 614.56)]),
    }
    indexes = [IndexInfo(f"{t}_pkey", t, ["id"], unique=True, primary=True) for t in tables]
    indexes += list(extra_indexes)
    return Catalog(tables, stats, indexes)


def index(table, column):
    return IndexInfo(f"idx_{table}_{column}", table, [column])