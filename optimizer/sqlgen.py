"""
Turn plans back into SQL, so that PostgreSQL itself can run them for the benchmark (Feature 7).

PostgreSQL has its own optimizer and normally ignores the order in which you write the tables.
It keeps an explicit JOIN order only when   SET join_collapse_limit = 1   is active. So:

    naive_sql      every table CROSS JOINed in FROM order, and ONE opaque filter on top
                   (CASE WHEN ... keeps PostgreSQL from pushing the conditions down,
                    exactly like our naive logical plan: cross products first, filter last)
    written_sql    conditions pushed down and turned into joins (our rewrite rules),
                   but the join ORDER is the one written in the query
    optimized_sql  the same, with the join order chosen by the optimizer (Feature 5)

Run the last two with join_collapse_limit = 1 and PostgreSQL has to follow our join tree.
It still chooses the join algorithms (hash join, nested loop ...) by itself.
"""
from typing import List, Optional

from .ast_nodes import Query
from .logical_plan import Join, Plan, Scan


def _first_scan(plan: Plan) -> Scan:
    if isinstance(plan, Scan):
        return plan
    for child in plan.children:
        return _first_scan(child)
    raise ValueError("plan without a table")


def _relation(table: str, alias: str) -> str:
    return table if alias == table else f"{table} AS {alias}"


def join_tree_sql(plan: Plan) -> str:
    """((a JOIN b ON ...) JOIN c ON ...) for a tree of Join nodes (leaves are the tables)."""
    if isinstance(plan, Join):
        left, right = join_tree_sql(plan.left), join_tree_sql(plan.right)
        if plan.predicates:
            return f"({left} JOIN {right} ON " + " AND ".join(str(p) for p in plan.predicates) + ")"
        return f"({left} CROSS JOIN {right})"
    scan = _first_scan(plan)
    return _relation(scan.table, scan.alias)


def _statement(query: Query, from_clause: str, where: Optional[str]) -> str:
    items = ", ".join(i.sql + (f" AS {i.alias}" if i.alias else "") for i in query.select)
    sql = f"SELECT {items}\nFROM {from_clause}"
    if where:
        sql += f"\nWHERE {where}"
    if query.group_by:
        sql += "\nGROUP BY " + ", ".join(str(c) for c in query.group_by)
    if query.order_by:
        sql += "\nORDER BY " + ", ".join(o.sql + (" DESC" if o.descending else " ASC") for o in query.order_by)
    if query.limit is not None:
        sql += f"\nLIMIT {query.limit}"
    return sql


def naive_sql(query: Query) -> str:
    """All tables cross-joined in FROM order; one filter that PostgreSQL cannot split or push down."""
    from_clause = " CROSS JOIN ".join(_relation(t.name, t.alias) for t in query.tables)
    where = None
    if query.predicates:
        where = "CASE WHEN " + " AND ".join(f"({p})" for p in query.predicates) + " THEN TRUE ELSE FALSE END"
    return _statement(query, from_clause, where)


def ordered_sql(query: Query, join_tree: Optional[Join]) -> str:
    """
    Explicit JOIN tree `join_tree` (conditions in ON) + the remaining conditions in WHERE.
    Without a join tree (a single table) the query is rebuilt as it is.
    """
    if join_tree is None:
        t = query.tables[0]
        from_clause, in_joins = _relation(t.name, t.alias), []
    else:
        from_clause, in_joins = join_tree_sql(join_tree)[1:-1], _join_predicates(join_tree)   # drop the outer ( )
    remaining = [str(p) for p in query.predicates]
    for used in in_joins:                            # every condition already in an ON clause leaves the WHERE list
        if used in remaining:
            remaining.remove(used)
    return _statement(query, from_clause, " AND ".join(remaining) if remaining else None)


def _join_predicates(plan: Plan) -> List[str]:
    found: List[str] = []
    if isinstance(plan, Join):
        found += [str(p) for p in plan.predicates]
        for child in plan.children:
            found += _join_predicates(child)
    return found