"""
Feature 2: statistics.

The cost model (Feature 4) must ESTIMATE how many rows each step produces
without actually running the query. To estimate it needs facts about the data:

    per table  : how many rows, how many disk pages
    per column : how many distinct values, how many NULLs, min value, max value
    per table  : which indexes exist

collect_statistics() gathers those facts by running ordinary SQL against
PostgreSQL (one scan per table). You run it once, save the result to a JSON
file, and the optimizer reads that file - it does not rescan the data each time.
"""
import datetime
import decimal
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

# column types for which MIN / MAX make sense and are cheap to compute
ORDERABLE_TYPES = {
    "smallint", "integer", "bigint", "numeric", "real", "double precision",
    "date", "timestamp without time zone", "timestamp with time zone",
    "character varying", "character", "text",
}


@dataclass
class ColumnStats:
    name: str
    data_type: str
    n_distinct: int                 # number of different non-NULL values
    null_count: int                 # rows where the column is NULL
    min_value: Optional[Any] = None  # int / float / str (dates stored as ISO text)
    max_value: Optional[Any] = None


@dataclass
class TableStats:
    name: str
    row_count: int                  # exact number of rows
    page_count: int                 # number of 8 KB disk pages the table occupies
    columns: Dict[str, ColumnStats] = field(default_factory=dict)

    @property
    def rows_per_page(self) -> float:
        return self.row_count / self.page_count if self.page_count else 0.0

    def null_fraction(self, column: str) -> float:
        return self.columns[column].null_count / self.row_count if self.row_count else 0.0


@dataclass
class IndexInfo:
    name: str
    table: str
    columns: List[str]              # indexed columns, in index order
    unique: bool = False
    primary: bool = False


def _json_safe(value: Any) -> Any:
    """Convert database values into something JSON can store."""
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.isoformat()
    return value


def collect_statistics(dsn: str, schema: str = "public"
                       ) -> Tuple[Dict[str, List[str]], Dict[str, TableStats], List[IndexInfo]]:
    """
    Returns (tables, stats, indexes):
        tables  : {table: [column names]}
        stats   : {table: TableStats}
        indexes : [IndexInfo, ...]
    """
    import psycopg2
    from psycopg2 import sql

    conn = psycopg2.connect(dsn)
    try:
        cur = conn.cursor()

        # 1. tables, columns and their types ---------------------------------------
        cur.execute("""
            SELECT c.table_name, c.column_name, c.data_type
            FROM information_schema.columns c
            JOIN information_schema.tables t
              ON t.table_schema = c.table_schema AND t.table_name = c.table_name
            WHERE c.table_schema = %s AND t.table_type = 'BASE TABLE'
            ORDER BY c.table_name, c.ordinal_position
        """, (schema,))
        tables: Dict[str, List[str]] = {}
        types: Dict[Tuple[str, str], str] = {}
        for table, column, dtype in cur.fetchall():
            tables.setdefault(table, []).append(column)
            types[(table, column)] = dtype
        if not tables:
            raise RuntimeError(f"No tables found in schema '{schema}'")

        # 2. per-table statistics: ONE query (one table scan) per table -----------------
        stats: Dict[str, TableStats] = {}
        for table, columns in tables.items():
            parts = [sql.SQL("COUNT(*)")]
            for col in columns:
                ident = sql.Identifier(col)
                parts.append(sql.SQL("COUNT(DISTINCT {})").format(ident))
                parts.append(sql.SQL("COUNT({})").format(ident))
                if types[(table, col)] in ORDERABLE_TYPES:
                    parts.append(sql.SQL("MIN({})").format(ident))
                    parts.append(sql.SQL("MAX({})").format(ident))
            query = sql.SQL("SELECT {} FROM {}").format(
                sql.SQL(", ").join(parts), sql.Identifier(schema, table))
            cur.execute(query)
            row = list(cur.fetchone())

            row_count = row.pop(0)
            col_stats: Dict[str, ColumnStats] = {}
            for col in columns:
                n_distinct, non_null = row.pop(0), row.pop(0)
                lo = hi = None
                if types[(table, col)] in ORDERABLE_TYPES:
                    lo, hi = _json_safe(row.pop(0)), _json_safe(row.pop(0))
                col_stats[col] = ColumnStats(col, types[(table, col)], n_distinct,
                                             row_count - non_null, lo, hi)

            cur.execute("SELECT pg_relation_size(to_regclass(%s)) / current_setting('block_size')::int",
                        (f'"{schema}"."{table}"',))
            stats[table] = TableStats(table, row_count, int(cur.fetchone()[0]), col_stats)

        # 3. indexes ---------------------------------------------------------------------
        cur.execute("""
            SELECT t.relname, i.relname, ix.indisunique, ix.indisprimary,
                   array_agg(a.attname ORDER BY k.ord)
            FROM pg_index ix
            JOIN pg_class t ON t.oid = ix.indrelid
            JOIN pg_class i ON i.oid = ix.indexrelid
            JOIN pg_namespace n ON n.oid = t.relnamespace
            CROSS JOIN LATERAL unnest(ix.indkey::int2[]) WITH ORDINALITY AS k(attnum, ord)
            JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum
            WHERE n.nspname = %s AND t.relkind = 'r'
            GROUP BY t.relname, i.relname, ix.indisunique, ix.indisprimary
            ORDER BY t.relname, i.relname
        """, (schema,))
        indexes = [IndexInfo(name=i, table=t, columns=list(cols), unique=u, primary=p)
                   for t, i, u, p, cols in cur.fetchall()]
        return tables, stats, indexes
    finally:
        conn.close()


def format_report(tables: Dict[str, List[str]], stats: Dict[str, TableStats],
                  indexes: List[IndexInfo]) -> str:
    out: List[str] = []
    for table in tables:
        ts = stats[table]
        out.append(f"\nTABLE {table}: {ts.row_count:,} rows, {ts.page_count:,} pages "
                   f"({ts.rows_per_page:.1f} rows/page)")
        out.append(f"  {'column':<14}{'type':<18}{'distinct':>10}{'nulls':>9}   min .. max")
        for c in ts.columns.values():
            rng = "" if c.min_value is None else f"{c.min_value} .. {c.max_value}"
            out.append(f"  {c.name:<14}{c.data_type[:17]:<18}{c.n_distinct:>10,}{c.null_count:>9,}   {rng}")
        for ix in (i for i in indexes if i.table == table):
            kind = "PRIMARY KEY" if ix.primary else ("UNIQUE" if ix.unique else "index")
            out.append(f"  [{kind}] {ix.name} on ({', '.join(ix.columns)})")
    return "\n".join(out)