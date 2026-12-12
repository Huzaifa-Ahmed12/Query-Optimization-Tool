"""
Catalog = the optimizer's knowledge about the database.

Feature 1 : table -> column names           (used by the parser to resolve names)
Feature 2 : + statistics and indexes        (used by the cost model later)

A catalog can come from three places:
    Catalog.from_postgres(dsn)               schema only (fast)
    Catalog.from_postgres(dsn, with_stats=True)   schema + statistics (scans the tables)
    Catalog.load("stats.json")               everything, read from a saved file (no DB needed)
"""
import json
from dataclasses import asdict
from typing import Dict, List, Optional

from .statistics import ColumnStats, IndexInfo, TableStats, collect_statistics


class Catalog:
    def __init__(self, tables: Dict[str, List[str]],
                 stats: Optional[Dict[str, TableStats]] = None,
                 indexes: Optional[List[IndexInfo]] = None):
        self._tables = {t.lower(): [c.lower() for c in cols] for t, cols in tables.items()}
        self.stats: Dict[str, TableStats] = {k.lower(): v for k, v in (stats or {}).items()}
        self.indexes: List[IndexInfo] = list(indexes or [])

    # ---- schema (Feature 1) ---------------------------------------------------
    def has_table(self, table: str) -> bool:
        return table.lower() in self._tables

    def columns(self, table: str) -> List[str]:
        return self._tables[table.lower()]

    def table_names(self) -> List[str]:
        return list(self._tables)

    # ---- statistics (Feature 2) -----------------------------------------------
    @property
    def has_stats(self) -> bool:
        return bool(self.stats)

    def table_stats(self, table: str) -> TableStats:
        try:
            return self.stats[table.lower()]
        except KeyError:
            raise KeyError(f"No statistics for table '{table}'. Run collect_stats first.") from None

    def column_stats(self, table: str, column: str) -> ColumnStats:
        return self.table_stats(table).columns[column.lower()]

    def indexes_for(self, table: str) -> List[IndexInfo]:
        return [i for i in self.indexes if i.table.lower() == table.lower()]

    def index_on(self, table: str, column: str) -> Optional[IndexInfo]:
        """An index whose FIRST column is `column` (the only kind that helps a filter on it)."""
        for ix in self.indexes_for(table):
            if ix.columns and ix.columns[0].lower() == column.lower():
                return ix
        return None

    # ---- save / load ----------------------------------------------------------
    def to_dict(self) -> dict:
        return {
            "tables": self._tables,
            "stats": {t: asdict(s) for t, s in self.stats.items()},
            "indexes": [asdict(i) for i in self.indexes],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Catalog":
        stats = {}
        for t, s in data.get("stats", {}).items():
            cols = {name: ColumnStats(**c) for name, c in s["columns"].items()}
            stats[t] = TableStats(s["name"], s["row_count"], s["page_count"], cols)
        indexes = [IndexInfo(**i) for i in data.get("indexes", [])]
        return cls(data["tables"], stats, indexes)

    def save(self, path: str) -> None:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, indent=2)

    @classmethod
    def load(cls, path: str) -> "Catalog":
        with open(path, encoding="utf-8") as f:
            return cls.from_dict(json.load(f))

    # ---- build from PostgreSQL ---------------------------------------------------
    @classmethod
    def from_postgres(cls, dsn: str, schema: str = "public", with_stats: bool = False) -> "Catalog":
        if with_stats:
            tables, stats, indexes = collect_statistics(dsn, schema)
            return cls(tables, stats, indexes)

        import psycopg2  # imported here so tests work without a database
        sql = """
            SELECT table_name, column_name
            FROM information_schema.columns
            WHERE table_schema = %s
            ORDER BY table_name, ordinal_position
        """
        tables: Dict[str, List[str]] = {}
        conn = psycopg2.connect(dsn)
        try:
            with conn.cursor() as cur:
                cur.execute(sql, (schema,))
                for table, column in cur.fetchall():
                    tables.setdefault(table, []).append(column)
        finally:
            conn.close()
        if not tables:
            raise RuntimeError(f"No tables found in schema '{schema}'. Did you run the schema SQL?")
        return cls(tables)


def demo_catalog() -> Catalog:
    """Same schema as sql/sample_schema.sql, for running without a database."""
    return Catalog({
        "customers":   ["id", "name", "city", "signup_date"],
        "products":    ["id", "name", "category", "price"],
        "orders":      ["id", "customer_id", "order_date", "total"],
        "order_items": ["id", "order_id", "product_id", "quantity", "unit_price"],
    })