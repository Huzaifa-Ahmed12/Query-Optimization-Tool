"""
Feature 5: join order selection.

A query over N tables can be joined in many different orders, and the order
matters a lot:  (customers x products) first is a disaster (no condition links
them, so every customer is paired with every product), while
(orders x customers) first is cheap.

JoinOrderPlanner extends PhysicalPlanner (Feature 4). Everything else stays
the same (scans, algorithms, costs); only the join tree is searched:

    N <= max_dp_tables   DYNAMIC PROGRAMMING over groups of tables (Selinger style)
    N  >  max_dp_tables  GREEDY: repeatedly merge the cheapest pair of groups

Dynamic programming idea, in one sentence:
    the best plan for a group of tables is the cheapest way to combine the best
    plans of two smaller groups, so we solve groups of size 1, then 2, then 3 ...
    and every smaller answer is reused instead of recomputed.

Rules used by the search:
    * a join of two groups uses every predicate that links them
    * "bushy" trees are allowed, e.g. (c JOIN o) JOIN (oi JOIN p)
    * pairs with NO linking predicate (cross products) are avoided, unless the
      query itself is disconnected
"""
import itertools
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from .ast_nodes import Predicate
from .catalog import Catalog
from .cost_model import DEFAULT_PARAMS, CostParams
from .logical_plan import Join, Plan
from .physical_plan import PhysNode, PhysicalPlanner, fmt_cost

MAX_DP_TABLES = 8
JOIN_OPS = ("BlockNestedLoop", "HashJoin", "IndexNestedLoop")


@dataclass
class SearchStats:
    """What the search did (useful evidence for the report)."""
    method: str                                   # "dynamic programming" or "greedy"
    tables: int
    groups_solved: int = 0                        # groups of tables for which a best plan was kept
    joins_costed: int = 0                         # (group, group) pairs that were costed
    seconds: float = 0.0
    top_splits: List[Tuple[str, float]] = field(default_factory=list)   # best ways to build the final group


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def flatten_joins(plan: Plan) -> Tuple[List[Plan], List[Predicate]]:
    """
    Take a tree of Join nodes apart into
        leaves      the inputs that are not joins (Scan, Filter(Scan), Prune(...))
        predicates  every join condition found in the tree
    """
    if isinstance(plan, Join):
        left, left_preds = flatten_joins(plan.left)
        right, right_preds = flatten_joins(plan.right)
        return left + right, left_preds + right_preds + list(plan.predicates)
    return [plan], []


def connecting(preds: Sequence[Predicate], left: set, right: set) -> Tuple[Predicate, ...]:
    """Predicates that need BOTH groups (so they can be applied when the two groups are joined)."""
    both = left | right
    return tuple(p for p in preds if p.tables <= both and not p.tables <= left and not p.tables <= right)


def _label(aliases) -> str:
    return "+".join(sorted(aliases))


def order_text(node: PhysNode) -> str:
    """The join order of a plan as text, e.g.  ((o JOIN c) JOIN (oi JOIN p))  - first = outer/probe side."""
    if node.op in JOIN_OPS:
        return "(" + order_text(node.children[0]) + " JOIN " + order_text(node.children[1]) + ")"
    if node.op == "IndexLookup":
        return _label(node.logical.aliases())
    if node.leaf is not None:
        return node.leaf.alias
    if node.children:
        return order_text(node.children[0])
    return node.op


def logical_order_text(plan: Plan) -> str:
    """The join order of a LOGICAL plan, as written in the query:  (((c JOIN o) JOIN oi) JOIN p)."""
    if isinstance(plan, Join):
        return "(" + logical_order_text(plan.left) + " JOIN " + logical_order_text(plan.right) + ")"
    return _label(plan.aliases())


def find_join_block(plan: Plan) -> Optional[Join]:
    """The topmost Join of a logical plan (the root of the tables-to-join part)."""
    if isinstance(plan, Join):
        return plan
    for child in plan.children:
        found = find_join_block(child)
        if found is not None:
            return found
    return None


# --------------------------------------------------------------------------- #
# The planner
# --------------------------------------------------------------------------- #
class JoinOrderPlanner(PhysicalPlanner):
    def __init__(self, catalog: Catalog, params: CostParams = DEFAULT_PARAMS,
                 max_dp_tables: int = MAX_DP_TABLES):
        super().__init__(catalog, params)
        self.max_dp_tables = max_dp_tables
        self.searches: List[SearchStats] = []

    def plan(self, logical: Plan) -> PhysNode:
        self.searches = []
        return super().plan(logical)

    # Called by PhysicalPlanner._plan for every Join node. We replace the whole
    # chain of joins by a search over all orders.
    def _join(self, node: Join) -> PhysNode:
        leaves, preds = flatten_joins(node)
        if len(leaves) < 3:                        # two inputs: join_phys already tries both sides
            return super()._join(node)
        planned = [self._plan(leaf) for leaf in leaves]
        aliases = [set(leaf.aliases()) for leaf in leaves]
        self._check_predicates(preds, aliases)
        if len(leaves) <= self.max_dp_tables:
            return self._dynamic_programming(planned, aliases, preds)
        return self._greedy(planned, aliases, preds)

    @staticmethod
    def _check_predicates(preds, aliases) -> None:
        for p in preds:
            touched = [i for i, a in enumerate(aliases) if p.tables & a]
            if len(touched) < 2:
                raise ValueError(f"Join condition {p} does not link two inputs")

    def _combine(self, a: PhysNode, b: PhysNode, preds: Tuple[Predicate, ...]) -> PhysNode:
        logical = Join(a.logical, b.logical, preds)
        return self.join_phys(a, b, preds, logical)

    # ------------------------------------------------------------------ dynamic programming
    def _dynamic_programming(self, planned, aliases, preds) -> PhysNode:
        started = time.perf_counter()
        n = len(planned)
        stats = SearchStats("dynamic programming", n)
        best: Dict[int, PhysNode] = {1 << i: planned[i] for i in range(n)}
        names: Dict[int, set] = {1 << i: aliases[i] for i in range(n)}
        full = (1 << n) - 1

        for size in range(2, n + 1):
            for combo in itertools.combinations(range(n), size):
                group = sum(1 << i for i in combo)
                names[group] = set().union(*(aliases[i] for i in combo))
                lowest = group & -group
                linked, unlinked = [], []
                part = (group - 1) & group                       # every proper non-empty subset
                while part:
                    if part & lowest:                            # each unordered split is seen once
                        rest = group ^ part
                        between = connecting(preds, names[part], names[rest])
                        (linked if between else unlinked).append((part, rest, between))
                    part = (part - 1) & group

                candidates = linked or unlinked                  # cross products only as a last resort
                options = []
                for part, rest, between in candidates:
                    node = self._combine(best[part], best[rest], between)
                    stats.joins_costed += 1
                    options.append((node.cost, part, node))
                options.sort(key=lambda o: o[0])
                best[group] = options[0][2]
                stats.groups_solved += 1

                if group == full:
                    stats.top_splits = [
                        (f"({_label(names[part])}) with ({_label(names[full ^ part])})", cost)
                        for cost, part, _ in options[:6]]

        stats.seconds = time.perf_counter() - started
        self.searches.append(stats)
        return best[full]

    # ------------------------------------------------------------------ greedy
    def _greedy(self, planned, aliases, preds) -> PhysNode:
        """For many tables: always merge the pair of groups whose join is cheapest."""
        started = time.perf_counter()
        stats = SearchStats("greedy", len(planned))
        groups = [(set(a), p) for a, p in zip(aliases, planned)]
        while len(groups) > 1:
            linked, unlinked = [], []
            for i, j in itertools.combinations(range(len(groups)), 2):
                between = connecting(preds, groups[i][0], groups[j][0])
                (linked if between else unlinked).append((i, j, between))
            best = None
            for i, j, between in (linked or unlinked):
                node = self._combine(groups[i][1], groups[j][1], between)
                stats.joins_costed += 1
                if best is None or node.cost < best[0].cost:
                    best = (node, i, j)
            node, i, j = best
            merged = (groups[i][0] | groups[j][0], node)
            groups = [g for k, g in enumerate(groups) if k not in (i, j)] + [merged]
            stats.groups_solved += 1
        stats.seconds = time.perf_counter() - started
        self.searches.append(stats)
        return groups[0][1]

    # ------------------------------------------------------------------ evidence for the report
    def left_deep_costs(self, logical: Plan, limit_tables: int = 7) -> List[Tuple[str, float]]:
        """
        Cost of every LEFT-DEEP join order (add one table at a time:  a -> b -> c -> d)
        that avoids cross products, cheapest first. Call it after plan() on the same planner.
        """
        block = find_join_block(logical)
        if block is None:
            return []
        leaves, preds = flatten_joins(block)
        if len(leaves) > limit_tables:
            return []
        planned = [self._plan(leaf) for leaf in leaves]
        aliases = [set(leaf.aliases()) for leaf in leaves]
        n = len(leaves)
        results: List[Tuple[str, float]] = []

        def extend(order: List[int], node: PhysNode, done: set) -> None:
            if len(order) == n:
                results.append((" -> ".join(_label(aliases[i]) for i in order), node.cost))
                return
            todo = [i for i in range(n) if i not in order]
            linked = [i for i in todo if connecting(preds, done, aliases[i])]
            for i in (linked or todo):
                if len(order) == 1 and order[0] > i:             # (a,b) and (b,a) cost the same
                    continue
                between = connecting(preds, done, aliases[i])
                extend(order + [i], self._combine(node, planned[i], between), done | aliases[i])

        for first in range(n):
            extend([first], planned[first], set(aliases[first]))
        results.sort(key=lambda r: r[1])
        return results


def describe_search(stats: SearchStats) -> str:
    lines = [f"Join order search: {stats.method}, {stats.tables} inputs, "
             f"{stats.groups_solved} table groups solved, {stats.joins_costed} joins costed "
             f"({stats.seconds * 1000:.1f} ms)"]
    if stats.top_splits:
        lines.append("  cheapest ways to build the final result (best first):")
        for text, cost in stats.top_splits:
            lines.append(f"    {text}: cost {fmt_cost(cost)}")
    return "\n".join(lines)