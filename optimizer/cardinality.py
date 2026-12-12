"""
Feature 4 (part 1): cardinality estimation.

"Cardinality" = number of rows. Before running a query the optimizer must GUESS
how many rows every step will produce, using only the statistics from Feature 2.

    selectivity of a condition = fraction of rows that pass it   (0.0 .. 1.0)

    rows after filter = rows * selectivity
    rows after join   = rows(left) * rows(right) * join selectivity

The guesses rest on three classic assumptions (they are wrong for skewed data,
and your report can show exactly where):
    1. UNIFORMITY   every distinct value is equally common
    2. INDEPENDENCE conditions on different columns do not influence each other
    3. CONTAINMENT  when joining, every value on the smaller side exists on the other side
"""
import datetime
from dataclasses import dataclass, replace
from typing import Dict, Optional, Sequence, Tuple

from .ast_nodes import ColumnRef, Literal, Predicate
from .catalog import Catalog

# Guesses used when statistics cannot answer (text ranges, LIKE, non-equi joins)
DEFAULT_RANGE_SELECTIVITY = 1.0 / 3.0
DEFAULT_LIKE_PREFIX = 0.1        # LIKE 'abc%'
DEFAULT_LIKE_ANYWHERE = 0.25     # LIKE '%abc'
DEFAULT_NON_EQUI_JOIN = 1.0 / 3.0

TUPLE_HEADER_BYTES = 24
TYPE_WIDTH = {
    "smallint": 2, "integer": 4, "bigint": 8, "real": 4, "double precision": 8,
    "numeric": 8, "date": 4, "timestamp without time zone": 8,
    "timestamp with time zone": 8, "boolean": 1,
}
DEFAULT_TEXT_WIDTH = 20          # varchar / text / char: assumed average width


def type_width(data_type: str) -> int:
    return TYPE_WIDTH.get(data_type, DEFAULT_TEXT_WIDTH)


def to_number(value, data_type: str) -> Optional[float]:
    """Turn a stored/literal value into a number so ranges can be interpolated."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        if data_type == "date" or data_type.startswith("timestamp"):
            try:
                return float(datetime.date.fromisoformat(value[:10]).toordinal())
            except ValueError:
                return None
        if data_type in TYPE_WIDTH:
            try:
                return float(value)
            except ValueError:
                return None
    return None


# --------------------------------------------------------------------------- #
# Estimate = what we believe about the output of one plan node
# --------------------------------------------------------------------------- #
@dataclass
class Est:
    rows: float
    columns: Tuple[ColumnRef, ...]            # columns flowing out of this node
    distinct: Dict[ColumnRef, float]          # estimated distinct values per column
    col_width: Dict[ColumnRef, int]           # bytes per column

    @property
    def width(self) -> int:
        """Estimated bytes per output row."""
        return TUPLE_HEADER_BYTES + sum(self.col_width[c] for c in self.columns)

    def restrict(self, columns: Sequence[ColumnRef]) -> "Est":
        """Same rows, fewer columns (this is what a Prune does)."""
        return replace(self, columns=tuple(columns))


class Estimator:
    def __init__(self, catalog: Catalog, alias_to_table: Dict[str, str]):
        self.catalog = catalog
        self.alias_to_table = alias_to_table

    # ---- helpers -----------------------------------------------------------
    def _col(self, ref: ColumnRef):
        return self.catalog.column_stats(self.alias_to_table[ref.table], ref.column)

    def _table(self, ref: ColumnRef):
        return self.catalog.table_stats(self.alias_to_table[ref.table])

    def _null_fraction(self, ref: ColumnRef) -> float:
        return self._table(ref).null_fraction(ref.column)

    # ---- base table -----------------------------------------------------------
    def scan(self, table: str, alias: str) -> Est:
        ts = self.catalog.table_stats(table)
        cols = tuple(ColumnRef(alias, c) for c in self.catalog.columns(table))
        return Est(
            rows=float(ts.row_count),
            columns=cols,
            distinct={ColumnRef(alias, c): max(1.0, float(ts.columns[c].n_distinct)) for c in ts.columns},
            col_width={ColumnRef(alias, c): type_width(ts.columns[c].data_type) for c in ts.columns},
        )

    # ---- selectivity of ONE condition ------------------------------------------
    def selectivity(self, p: Predicate) -> float:
        """Fraction of rows of the column's table that satisfy a single-table condition."""
        cs = self._col(p.left)
        not_null = 1.0 - self._null_fraction(p.left)
        n_distinct = max(1.0, float(cs.n_distinct))
        eq = not_null / n_distinct

        if p.op == "IS NULL":
            return self._null_fraction(p.left)

        if isinstance(p.right, ColumnRef):                       # same-table column comparison
            if p.op == "=":
                return 1.0 / max(1.0, n_distinct, self._col(p.right).n_distinct)
            return DEFAULT_RANGE_SELECTIVITY

        if p.op == "=":
            return 0.0 if self._outside_range(cs, p.right) else eq
        if p.op == "<>":
            return max(0.0, not_null - eq)
        if p.op == "IN":
            inside = [v for v in p.right if not self._outside_range(cs, v)]
            return min(not_null, len(inside) * eq)
        if p.op == "LIKE":
            pattern = str(p.right.value)
            if "%" not in pattern and "_" not in pattern:
                return eq
            fraction = DEFAULT_LIKE_ANYWHERE if pattern.startswith("%") else DEFAULT_LIKE_PREFIX
            return not_null * fraction
        if p.op in ("<", "<=", ">", ">="):
            return not_null * self._range_fraction(cs, p.op, p.right)
        if p.op == "BETWEEN":
            low, high = p.right
            frac_high = self._fraction_below(cs, high)
            frac_low = self._fraction_below(cs, low)
            if frac_high is None or frac_low is None:
                return not_null * DEFAULT_RANGE_SELECTIVITY
            return not_null * max(0.0, frac_high - frac_low)
        return DEFAULT_RANGE_SELECTIVITY

    @staticmethod
    def _bounds(cs):
        return to_number(cs.min_value, cs.data_type), to_number(cs.max_value, cs.data_type)

    def _outside_range(self, cs, literal: Literal) -> bool:
        lo, hi = self._bounds(cs)
        v = to_number(literal.value, cs.data_type)
        return None not in (lo, hi, v) and (v < lo or v > hi)

    def _fraction_below(self, cs, literal: Literal) -> Optional[float]:
        """Fraction of values <= literal, assuming values are spread evenly between min and max."""
        lo, hi = self._bounds(cs)
        v = to_number(literal.value, cs.data_type)
        if None in (lo, hi, v):
            return None
        if hi == lo:
            return 1.0 if v >= lo else 0.0
        return min(1.0, max(0.0, (v - lo) / (hi - lo)))

    def _range_fraction(self, cs, op: str, literal: Literal) -> float:
        below = self._fraction_below(cs, literal)
        if below is None:
            return DEFAULT_RANGE_SELECTIVITY
        return below if op in ("<", "<=") else 1.0 - below

    # ---- filter ---------------------------------------------------------------------
    def filter(self, est: Est, preds: Sequence[Predicate]) -> Est:
        """Apply single-table conditions. Conditions are assumed INDEPENDENT: selectivities multiply."""
        sel = 1.0
        for p in preds:
            sel *= self.selectivity(p)
        rows = max(1.0, est.rows * sel)
        distinct = {c: max(1.0, min(v, rows)) for c, v in est.distinct.items()}
        for p in preds:                                    # value pinned down by the condition
            if p.op == "=" and isinstance(p.right, Literal):
                distinct[p.left] = 1.0
            elif p.op == "IN":
                distinct[p.left] = max(1.0, min(distinct[p.left], float(len(p.right))))
        return replace(est, rows=rows, distinct=distinct)

    # ---- join -------------------------------------------------------------------------
    def join_selectivity(self, left: Est, right: Est, preds: Sequence[Predicate]) -> float:
        known = {**left.distinct, **right.distinct}
        sel = 1.0
        for p in preds:
            if p.is_join:                                  # a.x = b.y  ->  1 / max(V(a.x), V(b.y))
                sel *= 1.0 / max(1.0, known[p.left], known[p.right])
            else:
                sel *= DEFAULT_NON_EQUI_JOIN
        return sel

    def join(self, left: Est, right: Est, preds: Sequence[Predicate]) -> Est:
        sel = self.join_selectivity(left, right, preds)
        rows = max(1.0, left.rows * right.rows * sel)
        distinct = {**left.distinct, **right.distinct}
        for p in preds:                                    # joined columns keep only the matching values
            if p.is_join:
                shared = min(distinct[p.left], distinct[p.right])
                distinct[p.left] = distinct[p.right] = shared
        distinct = {c: max(1.0, min(v, rows)) for c, v in distinct.items()}
        return Est(rows, left.columns + right.columns, distinct, {**left.col_width, **right.col_width})