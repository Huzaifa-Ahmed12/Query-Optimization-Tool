"""
Feature 3 (part 2): rule-based rewriting.

Each rule takes a logical plan and returns an EQUIVALENT plan that is cheaper
to run. No statistics are needed: these rewrites are (almost) always a win,
which is why they are done before the cost-based search of Features 4 and 5.

    Rule 1  Predicate pushdown            filter rows as early as possible
    Rule 2  Cross product + filter -> join   turn  A x B + WHERE a.x=b.y  into  A JOIN B
    Rule 3  Projection pushdown           carry only the columns that are still needed

rewrite() applies the rules in this order, records a before/after step for
each, and re-validates the plan after every rule.
"""
from dataclasses import dataclass
from typing import Callable, FrozenSet, List, Set, Tuple

from .ast_nodes import ColumnRef, Predicate
from .catalog import Catalog
from .logical_plan import (Aggregate, Filter, Join, Limit, Plan, Project, Prune,
                           Scan, Sort, validate_plan)


@dataclass
class RewriteContext:
    catalog: Catalog


# --------------------------------------------------------------------------- #
# Rule 1: predicate pushdown
# --------------------------------------------------------------------------- #
def _wrap(plan: Plan, preds: Tuple[Predicate, ...]) -> Plan:
    return Filter(plan, preds) if preds else plan


def _push(plan: Plan, preds: Tuple[Predicate, ...]) -> Plan:
    """Place `preds` as deep inside `plan` as they can go."""
    if isinstance(plan, Filter):                      # merge with a filter already here
        return _push(plan.child, plan.predicates + preds)

    if isinstance(plan, Join):
        left_aliases, right_aliases = plan.left.aliases(), plan.right.aliases()
        to_left, to_right, stay = [], [], []
        for p in preds:
            if p.tables <= left_aliases:
                to_left.append(p)                     # only needs the left input
            elif p.tables <= right_aliases:
                to_right.append(p)                    # only needs the right input
            else:
                stay.append(p)                        # needs both: must stay above this join
        new_join = Join(_push(plan.left, tuple(to_left)),
                        _push(plan.right, tuple(to_right)),
                        plan.predicates)
        return _wrap(new_join, tuple(stay))

    return _wrap(plan, preds)                         # Scan (or anything we do not push through)


def predicate_pushdown(plan: Plan, ctx: RewriteContext) -> Plan:
    if isinstance(plan, Filter):
        return _push(plan.child, plan.predicates)
    return plan.with_children(tuple(predicate_pushdown(c, ctx) for c in plan.children))


# --------------------------------------------------------------------------- #
# Rule 2: cross product + filter -> join
# --------------------------------------------------------------------------- #
def merge_filters_into_joins(plan: Plan, ctx: RewriteContext) -> Plan:
    plan = plan.with_children(tuple(merge_filters_into_joins(c, ctx) for c in plan.children))

    if isinstance(plan, Filter) and isinstance(plan.child, Join):
        join = plan.child
        left_aliases, right_aliases = join.left.aliases(), join.right.aliases()
        absorbed, rest = [], []
        for p in plan.predicates:
            # a condition that needs tables from BOTH sides of this join is a join condition
            if p.tables & left_aliases and p.tables & right_aliases and p.tables <= (left_aliases | right_aliases):
                absorbed.append(p)
            else:
                rest.append(p)
        if absorbed:
            new_join = Join(join.left, join.right, join.predicates + tuple(absorbed))
            return _wrap(new_join, tuple(rest))
    return plan


# --------------------------------------------------------------------------- #
# Rule 3: projection pushdown
# --------------------------------------------------------------------------- #
def _leaf_prune(node: Plan, required: FrozenSet[ColumnRef], catalog: Catalog) -> Plan:
    """node is a Scan or a Filter directly on a Scan. Drop the columns nobody above needs."""
    (alias,) = node.aliases()
    scan = node if isinstance(node, Scan) else node.child
    keep = sorted((c for c in required if c.table == alias), key=lambda c: c.column)
    if keep and len(keep) < len(catalog.columns(scan.table)):
        return Prune(node, tuple(keep))
    return node


def _prune(plan: Plan, required: FrozenSet[ColumnRef], catalog: Catalog) -> Plan:
    """`required` = base columns that operators ABOVE this node still need from it."""
    if isinstance(plan, Limit):
        return plan.with_children((_prune(plan.child, required, catalog),))

    if isinstance(plan, Sort):
        extra = frozenset(c for o in plan.order_by if not o.refers_to_alias for c in o.columns)
        return plan.with_children((_prune(plan.child, required | extra, catalog),))

    if isinstance(plan, (Project, Aggregate)):
        need: Set[ColumnRef] = set(required)
        for item in plan.items:
            need |= set(item.columns)
        if isinstance(plan, Aggregate):
            need |= set(plan.group_by)
        return plan.with_children((_prune(plan.child, frozenset(need), catalog),))

    if isinstance(plan, Filter):
        if isinstance(plan.child, Scan):                       # Scan -> Filter -> Prune
            return _leaf_prune(plan, required, catalog)
        filter_cols = frozenset(c for p in plan.predicates for c in p.columns())
        return plan.with_children((_prune(plan.child, required | filter_cols, catalog),))

    if isinstance(plan, Join):
        join_cols = frozenset(c for p in plan.predicates for c in p.columns())
        need = required | join_cols
        left = _prune(plan.left, frozenset(c for c in need if c.table in plan.left.aliases()), catalog)
        right = _prune(plan.right, frozenset(c for c in need if c.table in plan.right.aliases()), catalog)
        return Join(left, right, plan.predicates)

    if isinstance(plan, Scan):
        return _leaf_prune(plan, required, catalog)

    return plan


def projection_pushdown(plan: Plan, ctx: RewriteContext) -> Plan:
    return _prune(plan, frozenset(), ctx.catalog)


# --------------------------------------------------------------------------- #
# The rule list and the engine
# --------------------------------------------------------------------------- #
@dataclass
class Rule:
    name: str
    description: str
    apply: Callable[[Plan, RewriteContext], Plan]


RULES: List[Rule] = [
    Rule("Predicate pushdown",
         "Move each single-table condition down onto the table it belongs to, "
         "so rows are thrown away BEFORE the joins instead of after.",
         predicate_pushdown),
    Rule("Cross product + filter -> join",
         "A condition like a.x = b.y sitting above a cross product is really a join "
         "condition. Attach it to the join so the join can use a join algorithm "
         "instead of building every pair of rows.",
         merge_filters_into_joins),
    Rule("Projection pushdown",
         "Drop columns as soon as nothing above needs them, so rows get "
         "narrower before they travel through the joins.",
         projection_pushdown),
]


@dataclass
class RewriteStep:
    rule: str
    description: str
    before: Plan
    after: Plan

    @property
    def changed(self) -> bool:
        return self.before != self.after


def rewrite(plan: Plan, catalog: Catalog) -> Tuple[Plan, List[RewriteStep]]:
    """Apply every rule once, in order. Returns the final plan and one step per rule."""
    ctx = RewriteContext(catalog)
    validate_plan(plan, catalog)
    steps: List[RewriteStep] = []
    for rule in RULES:
        new_plan = rule.apply(plan, ctx)
        validate_plan(new_plan, catalog)          # a buggy rule fails loudly here
        steps.append(RewriteStep(rule.name, rule.description, plan, new_plan))
        plan = new_plan
    return plan, steps