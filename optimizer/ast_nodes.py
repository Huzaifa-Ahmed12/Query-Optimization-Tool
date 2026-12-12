"""
Our own query representation (the "AST" the rest of the optimizer will use).

sqlglot gives us a big, generic syntax tree. We convert it into these small
dataclasses so later features (logical plan, rewrite rules, cost model) never
have to know anything about sqlglot.
"""
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple


@dataclass(frozen=True)
class ColumnRef:
    """A fully resolved column: table ALIAS + column name (both lowercase)."""
    table: str
    column: str

    def __str__(self) -> str:
        return f"{self.table}.{self.column}"


@dataclass(frozen=True)
class Literal:
    """A constant value: 10, 3.5 or 'Karachi' (dates are kept as strings)."""
    value: Any
    def __str__(self) -> str:
        if isinstance(self.value, str):
            return "'" + self.value.replace("'", "''") + "'"   # O'Brien -> 'O''Brien'
        return str(self.value)


@dataclass(frozen=True)
class Predicate:
    """
    One condition from WHERE / JOIN ... ON, always in the shape
        <column> <op> <right side>
    op is one of:  =  <>  <  <=  >  >=  IN  BETWEEN  LIKE  IS NULL
    right is:
        ColumnRef            for   a.x = b.y
        Literal              for   a.x > 10
        tuple[Literal,...]   for   IN (..)  and  BETWEEN (low, high)
        None                 for   IS NULL
    """
    left: ColumnRef
    op: str
    right: Any = None

    @property
    def tables(self) -> Set[str]:
        t = {self.left.table}
        if isinstance(self.right, ColumnRef):
            t.add(self.right.table)
        return t

    @property
    def is_join(self) -> bool:
        """Equi-join condition between two DIFFERENT tables (a.x = b.y)."""
        return (self.op == "="
                and isinstance(self.right, ColumnRef)
                and self.right.table != self.left.table)

    @property
    def is_filter(self) -> bool:
        """Condition that touches only ONE table (can be pushed down to it)."""
        return len(self.tables) == 1

    def columns(self) -> List[ColumnRef]:
        cols = [self.left]
        if isinstance(self.right, ColumnRef):
            cols.append(self.right)
        return cols

    def __str__(self) -> str:
        if self.op == "IS NULL":
            return f"{self.left} IS NULL"
        if self.op == "IN":
            return f"{self.left} IN ({', '.join(map(str, self.right))})"
        if self.op == "BETWEEN":
            return f"{self.left} BETWEEN {self.right[0]} AND {self.right[1]}"
        return f"{self.left} {self.op} {self.right}"


@dataclass(frozen=True)
class TableRef:
    name: str    # real table name, e.g. "customers"
    alias: str   # name used in the query, e.g. "c" (equals name if no alias)


@dataclass
class SelectItem:
    kind: str                       # "column" | "aggregate" | "expression"
    sql: str                        # SQL text with every column fully qualified
    columns: Tuple[ColumnRef, ...]  # columns this item reads
    func: Optional[str] = None      # SUM / COUNT / ... for kind == "aggregate"
    alias: Optional[str] = None     # AS name
    has_agg: bool = False           # contains an aggregate function?


@dataclass
class OrderItem:
    sql: str
    columns: Tuple[ColumnRef, ...]
    descending: bool = False
    refers_to_alias: bool = False   # ORDER BY revenue  (revenue = a SELECT alias)


@dataclass
class Query:
    sql: str
    tables: List[TableRef]
    select: List[SelectItem]
    predicates: List[Predicate]     # WHERE conditions + JOIN ... ON conditions
    group_by: List[ColumnRef] = field(default_factory=list)
    order_by: List[OrderItem] = field(default_factory=list)
    limit: Optional[int] = None
    warnings: List[str] = field(default_factory=list)

    # ---- helpers the later features will use --------------------------------
    @property
    def alias_to_table(self) -> Dict[str, str]:
        return {t.alias: t.name for t in self.tables}

    @property
    def join_predicates(self) -> List[Predicate]:
        return [p for p in self.predicates if p.is_join]

    def filters_for(self, alias: str) -> List[Predicate]:
        """Single-table conditions for one table (used by predicate pushdown)."""
        return [p for p in self.predicates if p.is_filter and alias in p.tables]

    def required_columns(self) -> Dict[str, Set[str]]:
        """Which columns of each table the query really needs (projection pushdown)."""
        need: Dict[str, Set[str]] = {t.alias: set() for t in self.tables}
        refs: List[ColumnRef] = []
        for s in self.select:
            refs += list(s.columns)
        for p in self.predicates:
            refs += p.columns()
        refs += self.group_by
        for o in self.order_by:
            refs += list(o.columns)
        for r in refs:
            need[r.table].add(r.column)
        return need

    # ---- pretty printing -----------------------------------------------------
    def pretty(self) -> str:
        out = ["QUERY STRUCTURE", "=" * 60]
        out.append("Tables:")
        for t in self.tables:
            out.append(f"  - {t.name}" + (f" AS {t.alias}" if t.alias != t.name else ""))
        out.append("Select:")
        for s in self.select:
            extra = f"  AS {s.alias}" if s.alias else ""
            out.append(f"  - [{s.kind}] {s.sql}{extra}")
        joins = [p for p in self.predicates if p.is_join]
        filters = [p for p in self.predicates if p.is_filter]
        other = [p for p in self.predicates if not p.is_join and not p.is_filter]
        out.append("Join conditions:")
        out += [f"  - {p}" for p in joins] or ["  (none)"]
        out.append("Filter conditions (single table):")
        out += [f"  - {p}" for p in filters] or ["  (none)"]
        if other:
            out.append("Other multi-table conditions:")
            out += [f"  - {p}" for p in other]
        if self.group_by:
            out.append("Group by: " + ", ".join(map(str, self.group_by)))
        if self.order_by:
            out.append("Order by: " + ", ".join(
                o.sql + (" DESC" if o.descending else " ASC") for o in self.order_by))
        if self.limit is not None:
            out.append(f"Limit: {self.limit}")
        for w in self.warnings:
            out.append(f"WARNING: {w}")
        return "\n".join(out)