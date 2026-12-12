"""
Feature 1: SQL parser.

    SQL text  --sqlglot-->  generic syntax tree  --this file-->  our Query object

Steps inside parse_sql():
    1. Parse the text with sqlglot (PostgreSQL dialect)
    2. Reject SQL we deliberately do not support (subqueries, OUTER JOIN, OR ...)
    3. Collect tables + aliases and check they exist in the catalog
    4. Resolve every column to  alias.column  (and catch unknown / ambiguous ones)
    5. Turn WHERE and JOIN ... ON into a flat list of Predicates
    6. Read SELECT, GROUP BY, ORDER BY, LIMIT
    7. Semantic checks (GROUP BY rules, accidental cross products)
"""
from typing import Dict, List, Optional, Tuple

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from .ast_nodes import (ColumnRef, Literal, OrderItem, Predicate, Query,
                        SelectItem, TableRef)
from .catalog import Catalog


class SQLValidationError(Exception):
    """The SQL is wrong (bad syntax, unknown table/column, ambiguous name ...)."""


class UnsupportedSQLError(Exception):
    """The SQL is valid but uses a feature this optimizer does not support."""


COMPARISONS = {exp.EQ: "=", exp.NEQ: "<>", exp.LT: "<", exp.LTE: "<=",
               exp.GT: ">", exp.GTE: ">="}
FLIPPED = {"=": "=", "<>": "<>", "<": ">", "<=": ">=", ">": "<", ">=": "<="}
AGGREGATES = {exp.Count: "COUNT", exp.Sum: "SUM", exp.Avg: "AVG",
              exp.Min: "MIN", exp.Max: "MAX"}


# --------------------------------------------------------------------------- #
# Column resolution
# --------------------------------------------------------------------------- #
class Resolver:
    """Turns a sqlglot Column node into ColumnRef(alias, column)."""

    def __init__(self, alias_to_table: Dict[str, str], catalog: Catalog,
                 select_aliases: Optional[set] = None):
        self.alias_to_table = alias_to_table
        self.catalog = catalog
        self.select_aliases = select_aliases or set()

    def resolve(self, col: exp.Column) -> ColumnRef:
        name = col.name.lower()
        qualifier = col.table.lower() if col.table else None

        if qualifier:                                   # c.city
            if qualifier not in self.alias_to_table:
                raise SQLValidationError(f"Unknown table or alias '{qualifier}' in '{col.sql()}'")
            table = self.alias_to_table[qualifier]
            if name not in self.catalog.columns(table):
                raise SQLValidationError(f"Table '{table}' has no column '{name}'")
            return ColumnRef(qualifier, name)

        matches = [a for a, t in self.alias_to_table.items()   # plain: city
                   if name in self.catalog.columns(t)]
        if not matches:
            raise SQLValidationError(f"Unknown column '{name}'")
        if len(matches) > 1:
            raise SQLValidationError(
                f"Column '{name}' is ambiguous (found in: {', '.join(matches)}). "
                f"Write it as alias.{name}")
        return ColumnRef(matches[0], name)

    def qualify_sql(self, node: exp.Expression) -> Tuple[str, Tuple[ColumnRef, ...]]:
        """Return (SQL text with all columns written as alias.column, columns used)."""
        used: List[ColumnRef] = []

        def fix(n):
            if isinstance(n, exp.Column) and not isinstance(n.this, exp.Star):
                if not n.table and n.name.lower() in self.select_aliases:
                    return n                              # ORDER BY some_alias
                ref = self.resolve(n)
                used.append(ref)
                return exp.column(ref.column, table=ref.table)
            return n

        text = node.transform(fix).sql(dialect="postgres")
        return text, tuple(dict.fromkeys(used))           # unique, keep order


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def _literal(node: exp.Expression) -> Literal:
    """Constant -> Literal. Supports 10, -5, 3.5, 'abc', DATE '2024-01-01', TRUE."""
    if isinstance(node, exp.Paren):
        return _literal(node.this)
    if isinstance(node, exp.Cast):                        # DATE '1995-01-01'
        return _literal(node.this)
    if isinstance(node, exp.Neg):
        inner = _literal(node.this)
        if isinstance(inner.value, (int, float)):
            return Literal(-inner.value)
    if isinstance(node, exp.Boolean):
        return Literal(bool(node.this))
    if isinstance(node, exp.Literal):
        if node.is_string:
            return Literal(node.name)
        text = node.name
        return Literal(int(text) if text.lstrip("-").isdigit() else float(text))
    raise UnsupportedSQLError(
        f"Only constant values are supported on the right side of a condition, got: {node.sql()}")


def _split_and(node: exp.Expression) -> List[exp.Expression]:
    """a AND b AND c  ->  [a, b, c]"""
    if isinstance(node, exp.Paren):
        return _split_and(node.this)
    if isinstance(node, exp.And):
        return _split_and(node.this) + _split_and(node.expression)
    return [node]


def _reject_unsupported(tree: exp.Expression) -> None:
    if not isinstance(tree, exp.Select):
        raise UnsupportedSQLError("Only plain SELECT statements are supported (no UNION etc.)")
    if tree.find(exp.With):
        raise UnsupportedSQLError("WITH / CTEs are not supported")
    if tree.find(exp.Subquery) or any(s is not tree for s in tree.find_all(exp.Select)):
        raise UnsupportedSQLError("Subqueries are not supported")
    if tree.find(exp.Or):
        raise UnsupportedSQLError("OR conditions are not supported (use AND only)")
    if tree.find(exp.Not):
        raise UnsupportedSQLError("NOT is not supported")
    if tree.find(exp.Window):
        raise UnsupportedSQLError("Window functions are not supported")
    if tree.args.get("having"):
        raise UnsupportedSQLError("HAVING is not supported")
    if tree.args.get("distinct"):
        raise UnsupportedSQLError("SELECT DISTINCT is not supported")
    for join in tree.args.get("joins") or []:
        if join.args.get("side"):
            raise UnsupportedSQLError(f"{join.args['side']} OUTER JOIN is not supported (inner joins only)")
        if join.args.get("using"):
            raise UnsupportedSQLError("JOIN ... USING is not supported, write JOIN ... ON a.x = b.x")


# --------------------------------------------------------------------------- #
# Main entry point
# --------------------------------------------------------------------------- #
def parse_sql(sql: str, catalog: Catalog) -> Query:
    # 1. Parse text -> sqlglot tree --------------------------------------------
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except ParseError as e:
        raise SQLValidationError(f"Syntax error: {e}") from e

    # 2. Reject what we do not support -----------------------------------------
    _reject_unsupported(tree)

    # 3. Tables and aliases ----------------------------------------------------
    from_clause = tree.args.get("from_") or tree.args.get("from")   # name differs by version
    if from_clause is None:
        raise SQLValidationError("Query has no FROM clause")

    table_nodes = [from_clause.this] + [j.this for j in tree.args.get("joins") or []]
    tables: List[TableRef] = []
    alias_to_table: Dict[str, str] = {}
    for node in table_nodes:
        if not isinstance(node, exp.Table):
            raise UnsupportedSQLError("Only plain tables are allowed in FROM / JOIN")
        name = node.name.lower()
        alias = (node.alias or node.name).lower()
        if not catalog.has_table(name):
            raise SQLValidationError(f"Unknown table '{name}'")
        if alias in alias_to_table:
            raise SQLValidationError(f"Duplicate table alias '{alias}'")
        alias_to_table[alias] = name
        tables.append(TableRef(name, alias))

    # SELECT aliases (needed so ORDER BY revenue works)
    select_aliases = {e.alias.lower() for e in tree.expressions if isinstance(e, exp.Alias)}
    res = Resolver(alias_to_table, catalog, select_aliases)

    # 5. Predicates: WHERE + every JOIN ... ON ---------------------------------
    conditions: List[exp.Expression] = []
    if tree.args.get("where"):
        conditions += _split_and(tree.args["where"].this)
    for join in tree.args.get("joins") or []:
        if join.args.get("on") is not None:
            conditions += _split_and(join.args["on"])
    predicates = [_build_predicate(c, res) for c in conditions]

    # 6a. SELECT list ------------------------------------------------------------
    select_items: List[SelectItem] = []
    for e in tree.expressions:
        select_items += _build_select_items(e, res, tables, catalog)

    # 6b. GROUP BY ---------------------------------------------------------------
    group_by: List[ColumnRef] = []
    group = tree.args.get("group")
    if group:
        for g in group.expressions:
            if not isinstance(g, exp.Column):
                raise UnsupportedSQLError("GROUP BY supports plain columns only")
            group_by.append(res.resolve(g))

    # 6c. ORDER BY ---------------------------------------------------------------
    order_by: List[OrderItem] = []
    order = tree.args.get("order")
    if order:
        for o in order.expressions:                       # o is exp.Ordered
            inner = o.this
            is_alias = (isinstance(inner, exp.Column) and not inner.table
                        and inner.name.lower() in select_aliases)
            text, cols = res.qualify_sql(inner)
            order_by.append(OrderItem(text, cols, bool(o.args.get("desc")), is_alias))

    # 6d. LIMIT ------------------------------------------------------------------
    limit = None
    if tree.args.get("limit"):
        value = _literal(tree.args["limit"].expression).value
        if not isinstance(value, int):
            raise SQLValidationError("LIMIT must be a whole number")
        limit = value

    query = Query(sql=sql.strip(), tables=tables, select=select_items,
                  predicates=predicates, group_by=group_by,
                  order_by=order_by, limit=limit)

    # 7. Semantic checks ---------------------------------------------------------
    _check_group_by(query)
    _check_connected(query)
    return query


# --------------------------------------------------------------------------- #
# Builders for the individual clauses
# --------------------------------------------------------------------------- #
def _column_of(node: exp.Expression, res: Resolver) -> ColumnRef:
    if isinstance(node, exp.Column):
        return res.resolve(node)
    raise UnsupportedSQLError(
        f"The left side of a condition must be a plain column, got: {node.sql()}")


def _build_predicate(cond: exp.Expression, res: Resolver) -> Predicate:
    # a.x <op> b.y   or   a.x <op> 10   or   10 <op> a.x
    for cls, op in COMPARISONS.items():
        if isinstance(cond, cls):
            left, right = cond.this, cond.expression
            if isinstance(left, exp.Column) and isinstance(right, exp.Column):
                return Predicate(res.resolve(left), op, res.resolve(right))
            if isinstance(left, exp.Column):
                return Predicate(res.resolve(left), op, _literal(right))
            if isinstance(right, exp.Column):                       # 10 < a.x  ->  a.x > 10
                return Predicate(res.resolve(right), FLIPPED[op], _literal(left))
            raise UnsupportedSQLError(f"Condition needs a column: {cond.sql()}")

    if isinstance(cond, exp.In):
        values = tuple(_literal(v) for v in cond.expressions)
        return Predicate(_column_of(cond.this, res), "IN", values)

    if isinstance(cond, exp.Between):
        low, high = _literal(cond.args["low"]), _literal(cond.args["high"])
        return Predicate(_column_of(cond.this, res), "BETWEEN", (low, high))

    if isinstance(cond, exp.Like):
        return Predicate(_column_of(cond.this, res), "LIKE", _literal(cond.expression))

    if isinstance(cond, exp.Is) and isinstance(cond.expression, exp.Null):
        return Predicate(_column_of(cond.this, res), "IS NULL")

    raise UnsupportedSQLError(f"Unsupported condition: {cond.sql()}")


def _build_select_items(e: exp.Expression, res: Resolver, tables: List[TableRef],
                        catalog: Catalog) -> List[SelectItem]:
    alias = None
    if isinstance(e, exp.Alias):
        alias, e = e.alias.lower(), e.this

    # SELECT *   or   SELECT c.*   -> expand into real columns
    if isinstance(e, exp.Star) or (isinstance(e, exp.Column) and isinstance(e.this, exp.Star)):
        wanted = [t for t in tables if isinstance(e, exp.Star) or t.alias == e.table.lower()]
        if not wanted:
            raise SQLValidationError(f"Unknown table in '{e.sql()}'")
        return [SelectItem("column", f"{t.alias}.{c}", (ColumnRef(t.alias, c),))
                for t in wanted for c in catalog.columns(t.name)]

    text, cols = res.qualify_sql(e)
    has_agg = e.find(exp.AggFunc) is not None or isinstance(e, tuple(AGGREGATES))

    if isinstance(e, exp.Column):
        return [SelectItem("column", text, cols, alias=alias)]
    for cls, func in AGGREGATES.items():
        if isinstance(e, cls):
            return [SelectItem("aggregate", text, cols, func=func, alias=alias, has_agg=True)]
    return [SelectItem("expression", text, cols, alias=alias, has_agg=has_agg)]


def _check_group_by(q: Query) -> None:
    grouped = bool(q.group_by) or any(s.has_agg for s in q.select)
    if not grouped:
        return
    allowed = set(q.group_by)
    for s in q.select:
        if s.has_agg:
            continue
        for c in s.columns:
            if c not in allowed:
                raise SQLValidationError(
                    f"Column '{c}' must appear in GROUP BY or be inside an aggregate function")


def _check_connected(q: Query) -> None:
    """Warn if some tables are not linked by any join condition (a cross product)."""
    if len(q.tables) < 2:
        return
    links = {}
    for p in q.join_predicates:
        links.setdefault(p.left.table, set()).add(p.right.table)
        links.setdefault(p.right.table, set()).add(p.left.table)
    seen, stack = set(), [q.tables[0].alias]
    while stack:
        t = stack.pop()
        if t not in seen:
            seen.add(t)
            stack += list(links.get(t, ()))
    missing = [t.alias for t in q.tables if t.alias not in seen]
    if missing:
        q.warnings.append(
            f"No join condition connects: {', '.join(missing)} "
            f"(this makes a cross product, which is extremely slow)")