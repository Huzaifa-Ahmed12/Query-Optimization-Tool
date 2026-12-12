"""
Feature 6: EXPLAIN output.

The optimizer's physical plan (PhysNode tree) is an internal data structure.
This module turns it into the format people already know from PostgreSQL:

    Hash Join  (cost=2018.00..14742.50 rows=9032 width=12)
      Hash Cond: (o.customer_id = c.id)
      ->  Seq Scan on orders o  (cost=0.00..12155.00 rows=166667 width=8)
            Filter: (o.order_date >= '2024-01-01')
      ->  Hash  (cost=2018.00..2018.00 rows=5000 width=12)
            ->  Seq Scan on customers c  (cost=0.00..2018.00 rows=5000 width=12)
                  Filter: (c.city = 'Karachi')

Two steps:
    build_explain(phys)   PhysNode tree  ->  ExplainNode tree  (names, conditions, costs)
    render_text(...)      ExplainNode tree -> PostgreSQL-style text
    render_json(...)      ExplainNode tree -> EXPLAIN (FORMAT JSON)-style JSON

Differences from our internal plan, on purpose, to look like PostgreSQL:
    * a HashJoin shows its build side under an extra "Hash" node
    * a BlockNestedLoop / IndexNestedLoop is called "Nested Loop"
    * the Project node disappears (PostgreSQL shows the column list as "Output")

"startup cost" = cost before the FIRST row can be returned. We only compute
total costs, so startup cost is derived by a simple rule (see startup_cost).
"""
import json
import re
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

from .ast_nodes import Predicate
from .cardinality import TUPLE_HEADER_BYTES
from .physical_plan import PhysNode


# --------------------------------------------------------------------------- #
# Small formatting helpers
# --------------------------------------------------------------------------- #
def num(x: float) -> str:
    """Cost format of PostgreSQL: two decimals (scientific notation for astronomically big numbers)."""
    return f"{x:.2f}" if abs(x) < 1e12 else f"{x:.2e}"


def count(x: float) -> str:
    return f"{x:.0f}" if abs(x) < 1e12 else f"{x:.2e}"


def cond(preds: Sequence) -> str:
    """((a = b) AND (c > 5)) like PostgreSQL prints conditions."""
    parts = [f"({p})" for p in preds]
    return parts[0] if len(parts) == 1 else "(" + " AND ".join(parts) + ")"


def startup_cost(node: PhysNode) -> float:
    """
    Cost spent before the first row comes out (a simple, explainable rule):
        scans                      0
        Sort, aggregates           whole cost (they must read everything first)
        Hash Join                  build the hash table (build side cost) + start of the probe side
        Nested Loop                start of the outer side (+ inner side, which is cheap to start)
        Limit / Filter / Project   same as the input
    """
    op = node.op
    if op in ("Sort", "HashAggregate", "Aggregate"):
        value = node.cost
    elif op == "HashJoin":
        probe, build = node.children
        value = build.cost + startup_cost(probe)
    elif op in ("BlockNestedLoop", "IndexNestedLoop"):
        value = sum(startup_cost(c) for c in node.children)
    elif op in ("Limit", "Filter", "Project") and node.children:
        value = startup_cost(node.children[0])
    else:
        value = 0.0
    return min(max(value, 0.0), node.cost)


# --------------------------------------------------------------------------- #
# The tree we print
# --------------------------------------------------------------------------- #
@dataclass
class ExplainNode:
    name: str                                    # "Hash Join", "Seq Scan", ...
    startup: float
    total: float
    rows: float
    width: int
    table: str = ""
    alias: str = ""
    index: str = ""
    props: List[Tuple[str, str]] = field(default_factory=list)   # ("Hash Cond", "(a = b)"), ...
    actual_rows: Optional[float] = None
    children: List["ExplainNode"] = field(default_factory=list)

    @property
    def relation(self) -> str:
        if not self.table:
            return ""
        return self.table if self.alias in ("", self.table) else f"{self.table} {self.alias}"

    def walk(self):
        yield self
        for c in self.children:
            yield from c.walk()


def _width(node: PhysNode) -> int:
    return max(1, node.est.width - TUPLE_HEADER_BYTES)


def _base(node: PhysNode, name: str, **kw) -> ExplainNode:
    return ExplainNode(name, startup_cost(node), node.cost, node.rows, _width(node),
                       actual_rows=node.actual_rows, **kw)


def _columns(node: PhysNode) -> str:
    return ", ".join(str(c) for c in node.est.columns)


# --------------------------------------------------------------------------- #
# PhysNode tree -> ExplainNode tree
# --------------------------------------------------------------------------- #
def build_explain(node: PhysNode, verbose: bool = False, parent: Optional[PhysNode] = None) -> ExplainNode:
    op = node.op

    if op == "Project":                          # PostgreSQL shows no Project node: list the columns instead
        child = build_explain(node.children[0], verbose, node)
        if verbose:
            child.props.insert(0, ("Output", node.detail))
        return child

    if op in ("SeqScan", "IndexScan"):
        return _scan(node, verbose)

    if op == "IndexLookup":
        return _lookup(node, parent)

    if op == "HashJoin":
        probe, build = node.children
        build_node = build_explain(build, verbose, node)
        hash_node = ExplainNode("Hash", build.cost, build.cost, build.rows, _width(build),
                                actual_rows=build.actual_rows, children=[build_node])
        out = _base(node, "Hash Join")
        out.props = [("Hash Cond", cond(node.logical.predicates))]
        out.children = [build_explain(probe, verbose, node), hash_node]
    elif op in ("BlockNestedLoop", "IndexNestedLoop"):
        out = _base(node, "Nested Loop")
        preds = list(node.logical.predicates)
        if op == "IndexNestedLoop":              # the join condition that the inner index lookup uses is shown there
            used = _index_cond_pred(node.children[1], preds)
            preds = [p for p in preds if p is not used]
        if preds:
            out.props = [("Join Filter", cond(preds))]
        out.children = [build_explain(c, verbose, node) for c in node.children]
    elif op in ("HashAggregate", "Aggregate"):
        out = _base(node, op)
        group = node.logical.group_by
        if group:
            out.props = [("Group Key", ", ".join(str(g) for g in group))]
        out.children = [build_explain(node.children[0], verbose, node)]
        if verbose:
            out.props.insert(0, ("Output", ", ".join(
                i.sql + (f" AS {i.alias}" if i.alias else "") for i in node.logical.items)))
        return out
    elif op == "Sort":
        out = _base(node, "Sort")
        out.props = [("Sort Key", node.detail)]
        out.children = [build_explain(node.children[0], verbose, node)]
        return out
    elif op == "Limit":
        out = _base(node, "Limit")
        out.children = [build_explain(node.children[0], verbose, node)]
        return out
    elif op == "Filter":                         # a filter that could not be pushed down
        out = _base(node, "Filter")
        out.props = [("Filter", cond(node.logical.predicates))]
        out.children = [build_explain(node.children[0], verbose, node)]
        return out
    else:
        raise ValueError(f"Cannot explain a {op} node")

    if verbose:
        out.props.insert(0, ("Output", _columns(node)))
    return out


def _scan(node: PhysNode, verbose: bool) -> ExplainNode:
    leaf = node.leaf
    filters = list(leaf.filters)
    if node.op == "SeqScan":
        out = _base(node, "Seq Scan", table=leaf.table, alias=leaf.alias)
        props = [("Filter", cond(filters))] if filters else []
    else:
        m = re.search(r" using (\S+) \(", node.detail)
        index = m.group(1) if m else ""
        used = next((p for p in filters if f"using {index} ({p})" in node.detail), None)
        rest = list(filters)
        if used is not None:
            rest.remove(used)
        out = _base(node, "Index Scan", table=leaf.table, alias=leaf.alias, index=index)
        props = ([("Index Cond", cond([used]))] if used is not None else []) \
            + ([("Filter", cond(rest))] if rest else [])
    if verbose:
        props.insert(0, ("Output", _columns(node)))
    out.props = props
    return out


_LOOKUP = re.compile(r"(\S+) AS (\S+) using (\S+) \((\S+) = outer value\)(?:  filter: (.*))?$")


def _index_cond_pred(lookup: PhysNode, preds: List[Predicate]) -> Optional[Predicate]:
    m = _LOOKUP.match(lookup.detail)
    if not m:
        return None
    column = m.group(4)
    return next((p for p in preds if p.is_join and column in (str(p.left), str(p.right))), None)


def _lookup(node: PhysNode, parent: Optional[PhysNode]) -> ExplainNode:
    """The inner side of an index nested loop: an index scan repeated once per outer row (cost shown is per loop)."""
    m = _LOOKUP.match(node.detail)
    out = ExplainNode("Index Scan", 0.0, 0.0, node.rows, _width(node))
    if parent is not None and parent.children:           # cost of ONE lookup (PostgreSQL also shows cost per loop)
        outer = parent.children[0]
        out.total = max(0.0, (parent.cost - outer.cost) / max(1.0, outer.rows))
    if not m:
        return out
    table, alias, index, column, filt = m.groups()
    out.table, out.alias, out.index = table, alias, index
    used = _index_cond_pred(node, list(parent.logical.predicates)) if parent is not None else None
    out.props = [("Index Cond", cond([used]) if used is not None else f"({column} = outer value)")]
    if filt:
        out.props.append(("Filter", f"({filt})"))
    return out


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #
def _header(n: ExplainNode) -> str:
    text = n.name
    if n.index:
        text += f" using {n.index}"
    if n.relation:
        text += f" on {n.relation}"
    text += f"  (cost={num(n.startup)}..{num(n.total)} rows={count(n.rows)} width={n.width})"
    if n.actual_rows is not None:
        big, small = max(n.rows, n.actual_rows), max(1.0, min(n.rows, n.actual_rows))
        text += f" (actual rows={count(n.actual_rows)}, estimate off by {big / small:.1f}x)"
    return text


def render_text(root: ExplainNode) -> str:
    lines: List[str] = []

    def walk(n: ExplainNode, arrow: Optional[int]) -> None:
        if arrow is None:                         # the root has no arrow
            lines.append(_header(n))
            inner = 2
        else:
            lines.append(" " * arrow + "->  " + _header(n))
            inner = arrow + 6
        for label, value in n.props:
            lines.append(" " * inner + f"{label}: {value}")
        for child in n.children:
            walk(child, inner)

    walk(root, None)
    return "\n".join(lines)


def _as_dict(n: ExplainNode) -> dict:
    d = {"Node Type": n.name}
    if n.index:
        d["Index Name"] = n.index
    if n.table:
        d["Relation Name"] = n.table
        d["Alias"] = n.alias or n.table
    d["Startup Cost"] = round(n.startup, 2)
    d["Total Cost"] = round(n.total, 2)
    d["Plan Rows"] = int(round(n.rows)) if n.rows < 1e15 else float(n.rows)
    d["Plan Width"] = n.width
    if n.actual_rows is not None:
        d["Actual Rows"] = int(round(n.actual_rows))
    for label, value in n.props:
        d[label] = value
    if n.children:
        d["Plans"] = [_as_dict(c) for c in n.children]
    return d


def render_json(root: ExplainNode) -> str:
    return json.dumps([{"Plan": _as_dict(root)}], indent=2)


def explain(phys: PhysNode, fmt: str = "text", verbose: bool = False) -> str:
    """One call: PhysNode tree -> EXPLAIN text (fmt='text') or JSON (fmt='json')."""
    tree = build_explain(phys, verbose)
    return render_json(tree) if fmt == "json" else render_text(tree)