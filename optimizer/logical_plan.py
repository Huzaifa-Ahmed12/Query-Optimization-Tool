"""
Feature 3 (part 1): the logical plan.

A logical plan is a TREE of relational-algebra operators that says WHAT work
is needed, not yet HOW. The leaves read tables, the operators above them
filter / join / group / sort, and the root produces the final result.

    build_logical_plan(query)  turns the Query from Feature 1 into the NAIVE plan:
        every table is cross-joined, ONE big filter sits on top, then
        aggregate/project, sort, limit.

The rewrite rules (rewrite_rules.py) then transform this naive plan into a
better, equivalent one.
"""
from dataclasses import dataclass, replace
from typing import List, Optional, Set, Tuple

from .ast_nodes import ColumnRef, OrderItem, Predicate, Query, SelectItem
from .catalog import Catalog


class PlanError(Exception):
    """A plan is internally inconsistent (e.g. a filter uses a column that is not available)."""


# --------------------------------------------------------------------------- #
# Base class
# --------------------------------------------------------------------------- #
class Plan:
    _child_fields: Tuple[str, ...] = ()

    @property
    def children(self) -> Tuple["Plan", ...]:
        return tuple(getattr(self, f) for f in self._child_fields)

    def with_children(self, children: Tuple["Plan", ...]) -> "Plan":
        """Same node, new children (plans are immutable, so we build a copy)."""
        return replace(self, **dict(zip(self._child_fields, children)))

    def aliases(self) -> Set[str]:
        """Aliases of all tables read anywhere below this node."""
        found: Set[str] = set()
        for c in self.children:
            found |= c.aliases()
        return found

    def label(self) -> str:
        raise NotImplementedError

    def pretty(self) -> str:
        lines: List[str] = []

        def walk(node: "Plan", depth: int) -> None:
            prefix = "" if depth == 0 else "   " * depth + "-> "
            lines.append(prefix + node.label())
            for child in node.children:
                walk(child, depth + 1)

        walk(self, 0)
        return "\n".join(lines)


def _cols(cols) -> str:
    return ", ".join(str(c) for c in cols)


def _items(items) -> str:
    return ", ".join(i.sql + (f" AS {i.alias}" if i.alias else "") for i in items)


# --------------------------------------------------------------------------- #
# Operators
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Scan(Plan):
    """Read every row of a table."""
    table: str
    alias: str

    def aliases(self) -> Set[str]:
        return {self.alias}

    def label(self) -> str:
        return f"Scan {self.table}" + (f" AS {self.alias}" if self.alias != self.table else "")


@dataclass(frozen=True)
class Filter(Plan):
    """Keep only the rows that satisfy ALL the predicates."""
    child: Plan
    predicates: Tuple[Predicate, ...]
    _child_fields = ("child",)

    def label(self) -> str:
        return "Filter " + " AND ".join(str(p) for p in self.predicates)


@dataclass(frozen=True)
class Join(Plan):
    """Combine two inputs. No predicates = cross product (every row with every row)."""
    left: Plan
    right: Plan
    predicates: Tuple[Predicate, ...] = ()
    _child_fields = ("left", "right")

    def label(self) -> str:
        if not self.predicates:
            return "Cross Join (no join condition)"
        return "Join ON " + " AND ".join(str(p) for p in self.predicates)


@dataclass(frozen=True)
class Prune(Plan):
    """Keep only some columns (drop the rest) so less data travels up the tree."""
    child: Plan
    columns: Tuple[ColumnRef, ...]
    _child_fields = ("child",)

    def label(self) -> str:
        return "Prune keep " + _cols(self.columns)


@dataclass(frozen=True)
class Project(Plan):
    """Compute the SELECT list."""
    child: Plan
    items: Tuple[SelectItem, ...]
    _child_fields = ("child",)

    def label(self) -> str:
        return "Project " + _items(self.items)


@dataclass(frozen=True)
class Aggregate(Plan):
    """GROUP BY + aggregate functions; also produces the SELECT list."""
    child: Plan
    group_by: Tuple[ColumnRef, ...]
    items: Tuple[SelectItem, ...]
    _child_fields = ("child",)

    def label(self) -> str:
        group = f"group by {_cols(self.group_by)} -> " if self.group_by else "(whole table) -> "
        return "Aggregate " + group + _items(self.items)


@dataclass(frozen=True)
class Sort(Plan):
    child: Plan
    order_by: Tuple[OrderItem, ...]
    _child_fields = ("child",)

    def label(self) -> str:
        return "Sort " + ", ".join(o.sql + (" DESC" if o.descending else " ASC") for o in self.order_by)


@dataclass(frozen=True)
class Limit(Plan):
    child: Plan
    count: int
    _child_fields = ("child",)

    def label(self) -> str:
        return f"Limit {self.count}"


# --------------------------------------------------------------------------- #
# Building the naive plan
# --------------------------------------------------------------------------- #
def build_logical_plan(query: Query) -> Plan:
    # 1. cross product of all tables, in the order written in FROM (left-deep tree)
    first, *rest = query.tables
    plan: Plan = Scan(first.name, first.alias)
    for t in rest:
        plan = Join(plan, Scan(t.name, t.alias), ())

    # 2. ONE filter on top with every condition (WHERE and JOIN ... ON)
    if query.predicates:
        plan = Filter(plan, tuple(query.predicates))

    # 3. aggregate or plain projection
    grouped = bool(query.group_by) or any(s.has_agg for s in query.select)
    if grouped:
        plan = Aggregate(plan, tuple(query.group_by), tuple(query.select))
    else:
        plan = Project(plan, tuple(query.select))

    # 4. sort and limit
    if query.order_by:
        plan = Sort(plan, tuple(query.order_by))
    if query.limit is not None:
        plan = Limit(plan, query.limit)
    return plan


# --------------------------------------------------------------------------- #
# Safety checks used by tests and by the rewrite engine
# --------------------------------------------------------------------------- #
def all_predicates(plan: Plan) -> List[Predicate]:
    """Every predicate stored anywhere in the plan (in Filter and Join nodes)."""
    found: List[Predicate] = []
    if isinstance(plan, (Filter, Join)):
        found += list(plan.predicates)
    for c in plan.children:
        found += all_predicates(c)
    return found


def validate_plan(plan: Plan, catalog: Catalog) -> None:
    """
    Raise PlanError if some operator uses a column that its input does not
    provide. Every rewrite rule is checked with this, so a buggy rule is
    caught immediately instead of silently producing wrong results.
    """
    _check(plan, catalog)


def _check(plan: Plan, catalog: Catalog) -> Optional[Set[ColumnRef]]:
    """Returns the base columns this node outputs (None above Project/Aggregate)."""
    def need(cols, available, who):
        if available is None:
            return
        missing = {c for c in cols if c not in available}
        if missing:
            raise PlanError(f"{who} needs {sorted(map(str, missing))} but its input does not provide them")

    if isinstance(plan, Scan):
        return {ColumnRef(plan.alias, c) for c in catalog.columns(plan.table)}

    if isinstance(plan, Filter):
        out = _check(plan.child, catalog)
        need([c for p in plan.predicates for c in p.columns()], out, "Filter")
        return out

    if isinstance(plan, Join):
        left, right = _check(plan.left, catalog), _check(plan.right, catalog)
        if plan.left.aliases() & plan.right.aliases():
            raise PlanError("Join inputs share a table alias")
        out = (left or set()) | (right or set())
        need([c for p in plan.predicates for c in p.columns()], out, "Join")
        return out

    if isinstance(plan, Prune):
        out = _check(plan.child, catalog)
        need(plan.columns, out, "Prune")
        return set(plan.columns)

    if isinstance(plan, (Project, Aggregate)):
        out = _check(plan.child, catalog)
        used = [c for i in plan.items for c in i.columns]
        if isinstance(plan, Aggregate):
            used += list(plan.group_by)
        need(used, out, type(plan).__name__)
        return None

    for child in plan.children:           # Sort, Limit
        _check(child, catalog)
    return None 