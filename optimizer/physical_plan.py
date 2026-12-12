"""
Feature 4 (part 3): from logical plan to physical plan.

A LOGICAL plan says what to do ("join customers with orders").
A PHYSICAL plan says HOW ("hash join, build the hash table from customers").

PhysicalPlanner walks a (rewritten) logical plan bottom-up. At every node it:
    1. estimates the output rows           (cardinality.py)
    2. lists the possible algorithms
    3. costs each one                      (cost_model.py)
    4. keeps the cheapest, and remembers the others in `alternatives`

    Scan  ->  SeqScan  or  IndexScan
    Join  ->  BlockNestedLoop  or  HashJoin  or  IndexNestedLoop     (both orientations)

The JOIN ORDER is still the one in the logical plan. Feature 5 (join_order.py)
searches for a better order, reusing exactly these cost and choice functions.
"""
from dataclasses import dataclass, field, replace
from typing import Iterator, List, Optional, Tuple

from .ast_nodes import ColumnRef, Predicate
from .cardinality import Est, Estimator
from .catalog import Catalog
from .cost_model import (DEFAULT_PARAMS, CostParams, aggregate_cost, block_nested_loop_cost,
                         hash_join_cost, index_nested_loop_cost, index_scan_cost, pages_for,
                         seq_scan_cost, sort_cost)
from .logical_plan import (Aggregate, Filter, Join, Limit, Plan, Project, Prune, Scan, Sort)

INDEXABLE_OPS = ("=", "<", "<=", ">", ">=", "BETWEEN")


def fmt_rows(x: float) -> str:
    return f"{x:,.0f}" if x < 1e12 else f"{x:.2e}"


def fmt_cost(x: float) -> str:
    return f"{x:,.1f}" if x < 1e12 else f"{x:.2e}"


@dataclass
class LeafInfo:
    """What a scan reads (kept so a join can replace the scan by index lookups)."""
    table: str
    alias: str
    filters: Tuple[Predicate, ...]


@dataclass
class PhysNode:
    op: str                                   # SeqScan, IndexScan, HashJoin, ...
    detail: str
    est: Est                                  # estimated output (rows, columns, ...)
    cost: float                               # estimated TOTAL cost, children included
    children: Tuple["PhysNode", ...] = ()
    logical: Optional[Plan] = None            # the logical node this implements
    alternatives: List[Tuple[str, float]] = field(default_factory=list)   # (what, total cost)
    leaf: Optional[LeafInfo] = None
    actual_rows: Optional[float] = None       # filled in by --analyze

    @property
    def rows(self) -> float:
        return self.est.rows

    def walk(self) -> Iterator["PhysNode"]:
        yield self
        for c in self.children:
            yield from c.walk()

    def _line(self) -> str:
        text = f"{self.op} {self.detail}  (rows={fmt_rows(self.rows)} cost={fmt_cost(self.cost)}"
        if self.actual_rows is not None:
            big, small = max(self.rows, self.actual_rows), max(1.0, min(self.rows, self.actual_rows))
            text += f" | ACTUAL rows={fmt_rows(self.actual_rows)}, off by {big / small:.1f}x"
        return text + ")"

    def pretty(self, show_alternatives: bool = False) -> str:
        lines: List[str] = []

        def walk(node: "PhysNode", depth: int) -> None:
            lines.append(("" if depth == 0 else "   " * depth + "-> ") + node._line())
            if show_alternatives and len(node.alternatives) > 1:
                for label, cost in node.alternatives:
                    lines.append("   " * (depth + 1) + f"   . considered {label}: cost {fmt_cost(cost)}")
            for child in node.children:
                walk(child, depth + 1)

        walk(self, 0)
        return "\n".join(lines)


def _scans(plan: Plan) -> Iterator[Scan]:
    if isinstance(plan, Scan):
        yield plan
    for c in plan.children:
        yield from _scans(c)


def _names(plan: Plan) -> str:
    return "+".join(sorted(plan.aliases()))


class PhysicalPlanner:
    def __init__(self, catalog: Catalog, params: CostParams = DEFAULT_PARAMS):
        self.catalog = catalog
        self.params = params
        self.est: Estimator

    def plan(self, logical: Plan) -> PhysNode:
        if not self.catalog.has_stats:
            raise ValueError("The catalog has no statistics. Run optimizer.collect_stats first.")
        self.est = Estimator(self.catalog, {s.alias: s.table for s in _scans(logical)})
        return self._plan(logical)

    def _pages(self, est: Est) -> int:
        return pages_for(est.rows, est.width, self.params)

    # ------------------------------------------------------------------ dispatch
    def _plan(self, node: Plan) -> PhysNode:
        if isinstance(node, Scan):
            return self._leaf(node, (), node)
        if isinstance(node, Filter):
            if isinstance(node.child, Scan):
                return self._leaf(node.child, node.predicates, node)
            return self._filter(node)
        if isinstance(node, Join):
            return self._join(node)
        if isinstance(node, Prune):                       # narrower rows, same cost
            child = self._plan(node.child)
            return replace(child, est=child.est.restrict(node.columns), logical=node,
                           detail=child.detail + f"  [keeps {len(node.columns)} cols]")
        if isinstance(node, Aggregate):
            return self._aggregate(node)
        if isinstance(node, Project):
            child = self._plan(node.child)
            cols = tuple(dict.fromkeys(c for i in node.items for c in i.columns))
            cost = child.cost + child.rows * self.params.cpu_operator_cost * len(node.items)
            return PhysNode("Project", ", ".join(i.sql for i in node.items),
                            child.est.restrict(cols), cost, (child,), node)
        if isinstance(node, Sort):
            child = self._plan(node.child)
            cost = child.cost + sort_cost(child.rows, self._pages(child.est), self.params)
            detail = ", ".join(o.sql + (" DESC" if o.descending else " ASC") for o in node.order_by)
            return PhysNode("Sort", detail, child.est, cost, (child,), node)
        if isinstance(node, Limit):
            child = self._plan(node.child)
            est = replace(child.est, rows=min(float(node.count), child.rows))
            return PhysNode("Limit", str(node.count), est, child.cost, (child,), node)
        raise TypeError(f"Cannot plan {type(node).__name__}")

    # ------------------------------------------------------------------ scans
    def _leaf(self, scan: Scan, filters: Tuple[Predicate, ...], logical: Plan) -> PhysNode:
        p = self.params
        ts = self.catalog.table_stats(scan.table)
        base = self.est.scan(scan.table, scan.alias)
        out = self.est.filter(base, filters) if filters else base
        name = f"{scan.table} AS {scan.alias}" if scan.alias != scan.table else scan.table
        where = lambda ps: ("  filter: " + " AND ".join(map(str, ps))) if ps else ""

        # (total cost, op, detail, label)
        options = [(seq_scan_cost(ts.page_count, ts.row_count, len(filters), p),
                    "SeqScan", name + where(filters), "SeqScan")]

        for pred in filters:
            if pred.op not in INDEXABLE_OPS or isinstance(pred.right, ColumnRef):
                continue
            index = self.catalog.index_on(scan.table, pred.left.column)
            if index is None:
                continue
            sel = self.est.selectivity(pred)
            matching = max(1.0, ts.row_count * sel)
            others = [f for f in filters if f is not pred]
            cost = index_scan_cost(ts.page_count, ts.row_count, matching, sel, len(others), p)
            options.append((cost, "IndexScan", f"{name} using {index.name} ({pred})" + where(others),
                            f"IndexScan using {index.name}"))

        options.sort(key=lambda o: o[0])
        cost, op, detail, _ = options[0]
        return PhysNode(op, detail, out, cost, (), logical,
                        [(label, c) for c, _, _, label in options],
                        LeafInfo(scan.table, scan.alias, tuple(filters)))

    # ------------------------------------------------------------------ filter above a join
    def _filter(self, node: Filter) -> PhysNode:
        child = self._plan(node.child)
        out = self.est.filter(child.est, node.predicates)
        cost = child.cost + child.rows * len(node.predicates) * self.params.cpu_operator_cost
        return PhysNode("Filter", " AND ".join(map(str, node.predicates)), out, cost, (child,), node)

    # ------------------------------------------------------------------ joins
    def _join(self, node: Join) -> PhysNode:
        left, right = self._plan(node.left), self._plan(node.right)
        return self.join_phys(left, right, node.predicates, node)

    def join_phys(self, left: PhysNode, right: PhysNode, preds: Tuple[Predicate, ...],
                  logical: Plan) -> PhysNode:
        """
        Best way to join two ALREADY PLANNED inputs: tries every algorithm in both
        orientations and keeps the cheapest. (Feature 5 calls this for every pair
        of table groups it considers.)
        """
        p = self.params
        out = self.est.join(left.est, right.est, preds)
        n = len(preds)
        cond = " AND ".join(map(str, preds)) if preds else "(no join condition)"
        has_equi = any(x.is_join for x in preds)

        # each candidate: (total cost, label, op, detail, children)
        cands: List[Tuple[float, str, str, str, Tuple[PhysNode, ...]]] = []
        for outer, inner in ((left, right), (right, left)):
            o_name, i_name = _names(outer.logical), _names(inner.logical)

            own = block_nested_loop_cost(outer.rows, self._pages(outer.est), inner.rows,
                                         self._pages(inner.est), n, out.rows, p)
            cands.append((outer.cost + inner.cost + own,
                          f"BlockNestedLoop outer={o_name} inner={i_name}",
                          "BlockNestedLoop", f"ON {cond}  [outer={o_name}, inner={i_name}]",
                          (outer, inner)))

            if has_equi:                                      # inner = build side, outer = probe side
                own = hash_join_cost(inner.rows, self._pages(inner.est), outer.rows,
                                     self._pages(outer.est), n, out.rows, p)
                cands.append((outer.cost + inner.cost + own,
                              f"HashJoin probe={o_name} build={i_name}",
                              "HashJoin", f"ON {cond}  [probe={o_name}, build={i_name}]",
                              (outer, inner)))

            lookup = self._index_lookup(outer, inner, preds, out, n)
            if lookup is not None:
                cands.append(lookup)

        cands.sort(key=lambda c: c[0])
        cost, _, op, detail, children = cands[0]
        return PhysNode(op, detail, out, cost, children, logical,
                        [(label, c) for c, label, _, _, _ in cands])

    def _index_lookup(self, outer: PhysNode, inner: PhysNode, preds: Tuple[Predicate, ...],
                      out: Est, n: int):
        """Index nested loop: possible when the inner side is ONE table with an index on the join column."""
        leaf = inner.leaf
        if leaf is None:
            return None
        for pred in preds:
            if not pred.is_join:
                continue
            col = pred.left if pred.left.table == leaf.alias else pred.right if pred.right.table == leaf.alias else None
            if col is None:
                continue
            index = self.catalog.index_on(leaf.table, col.column)
            if index is None:
                continue
            ts = self.catalog.table_stats(leaf.table)
            matches = ts.row_count / max(1.0, float(ts.columns[col.column].n_distinct))
            own = index_nested_loop_cost(outer.rows, matches, len(leaf.filters), out.rows, self.params)
            filt = ("  filter: " + " AND ".join(map(str, leaf.filters))) if leaf.filters else ""
            lookup = PhysNode("IndexLookup",
                              f"{leaf.table} AS {leaf.alias} using {index.name} ({col} = outer value){filt}",
                              replace(inner.est, rows=max(1.0, matches)), 0.0, (), inner.logical)
            o_name = _names(outer.logical)
            cond = " AND ".join(map(str, preds))
            return (outer.cost + own,
                    f"IndexNestedLoop outer={o_name} inner={leaf.alias} via {index.name}",
                    "IndexNestedLoop", f"ON {cond}  [outer={o_name}, inner={leaf.alias} via index]",
                    (outer, lookup))
        return None

    # ------------------------------------------------------------------ aggregate
    def _aggregate(self, node: Aggregate) -> PhysNode:
        child = self._plan(node.child)
        est = child.est
        groups = 1.0
        for g in node.group_by:
            groups *= est.distinct.get(g, est.rows)
        groups = max(1.0, min(est.rows, groups)) if node.group_by else 1.0
        n_aggs = sum(1 for i in node.items if i.has_agg)
        cost = child.cost + aggregate_cost(est.rows, groups, n_aggs, self.params)
        out = replace(est, rows=groups, columns=tuple(node.group_by),
                      distinct={c: max(1.0, min(v, groups)) for c, v in est.distinct.items()})
        op = "HashAggregate" if node.group_by else "Aggregate"
        detail = ("group by " + ", ".join(map(str, node.group_by)) + " -> " if node.group_by else "") \
            + ", ".join(i.sql + (f" AS {i.alias}" if i.alias else "") for i in node.items)
        return PhysNode(op, detail, out, cost, (child,), node)