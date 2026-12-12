import pytest

from optimizer.catalog import demo_catalog
from optimizer.logical_plan import (Filter, Join, Plan, Prune, Scan, all_predicates,
                                    build_logical_plan, validate_plan)
from optimizer.parser import parse_sql
from optimizer.rewrite_rules import (RULES, RewriteContext, merge_filters_into_joins,
                                     predicate_pushdown, projection_pushdown, rewrite)

CAT = demo_catalog()
CTX = RewriteContext(CAT)

BIG = """
SELECT c.name, SUM(oi.quantity * oi.unit_price) AS revenue
FROM customers c, orders o, order_items oi, products p
WHERE c.id = o.customer_id AND o.id = oi.order_id AND oi.product_id = p.id
  AND c.city = 'Karachi' AND p.category = 'Books' AND o.order_date >= DATE '2024-01-01'
GROUP BY c.name ORDER BY revenue DESC LIMIT 10
"""

QUERIES = [
    BIG,
    "SELECT c.name FROM customers c WHERE c.city = 'X'",
    "SELECT c.name FROM customers c JOIN orders o ON c.id = o.customer_id WHERE o.total > 100",
    "SELECT * FROM products WHERE price BETWEEN 5 AND 10",
    "SELECT COUNT(*) FROM orders o JOIN order_items oi ON o.id = oi.order_id",
    "SELECT c.city, COUNT(*) AS n FROM customers c, orders o WHERE c.id = o.customer_id GROUP BY c.city ORDER BY n DESC",
    "SELECT o.id FROM orders o, order_items oi WHERE o.id = oi.order_id AND o.total > oi.unit_price",
    "SELECT c.name FROM customers c, products p",
    "SELECT p.name FROM products p ORDER BY p.price DESC LIMIT 5",
]


def nodes(plan: Plan):
    yield plan
    for c in plan.children:
        yield from nodes(c)


def naive(sql):
    return build_logical_plan(parse_sql(sql, CAT))


# ---- rule 1 -------------------------------------------------------------------
def test_pushdown_puts_filters_on_scans():
    plan = predicate_pushdown(naive(BIG), CTX)
    on_scan = {f.child.alias: [str(p) for p in f.predicates]
               for f in nodes(plan) if isinstance(f, Filter) and isinstance(f.child, Scan)}
    assert on_scan == {"c": ["c.city = 'Karachi'"],
                       "o": ["o.order_date >= '2024-01-01'"],
                       "p": ["p.category = 'Books'"]}


def test_pushdown_keeps_join_conditions_above_their_join():
    plan = predicate_pushdown(naive(BIG), CTX)
    above_joins = [f for f in nodes(plan) if isinstance(f, Filter) and isinstance(f.child, Join)]
    assert len(above_joins) == 3
    assert all(len(f.predicates) == 1 for f in above_joins)


# ---- rule 2 -------------------------------------------------------------------
def test_merge_creates_real_joins():
    plan = merge_filters_into_joins(predicate_pushdown(naive(BIG), CTX), CTX)
    joins = [j for j in nodes(plan) if isinstance(j, Join)]
    assert len(joins) == 3 and all(j.predicates for j in joins)
    assert not any(isinstance(f, Filter) and isinstance(f.child, Join) for f in nodes(plan))


def test_missing_join_condition_stays_a_cross_join():
    final, _ = rewrite(naive("SELECT c.name FROM customers c, products p"), CAT)
    joins = [j for j in nodes(final) if isinstance(j, Join)]
    assert len(joins) == 1 and not joins[0].predicates


def test_non_equi_join_condition_is_attached_too():
    final, _ = rewrite(naive("SELECT o.id FROM orders o, order_items oi WHERE o.id = oi.order_id AND o.total > oi.unit_price"), CAT)
    (join,) = [j for j in nodes(final) if isinstance(j, Join)]
    assert len(join.predicates) == 2


# ---- rule 3 -------------------------------------------------------------------
def test_projection_pushdown_columns():
    final, _ = rewrite(naive(BIG), CAT)
    kept = {next(iter(p.aliases())): [str(c) for c in p.columns] for p in nodes(final) if isinstance(p, Prune)}
    assert kept == {
        "c": ["c.id", "c.name"],                      # city was only needed by the filter
        "o": ["o.customer_id", "o.id"],               # order_date was only needed by the filter
        "oi": ["oi.order_id", "oi.product_id", "oi.quantity", "oi.unit_price"],
        "p": ["p.id"],
    }   


def test_select_star_needs_no_pruning():
    final, _ = rewrite(naive("SELECT * FROM products WHERE price BETWEEN 5 AND 10"), CAT)
    assert not any(isinstance(n, Prune) for n in nodes(final))


def test_count_star_prunes_nothing_it_cannot_name():
    final, _ = rewrite(naive("SELECT COUNT(*) FROM orders o"), CAT)
    assert not any(isinstance(n, Prune) for n in nodes(final))


def test_order_by_column_is_kept():
    final, _ = rewrite(naive("SELECT p.name FROM products p ORDER BY p.price DESC LIMIT 5"), CAT)
    (prune,) = [n for n in nodes(final) if isinstance(n, Prune)]
    assert {c.column for c in prune.columns} == {"name", "price"}


# ---- properties that must hold for EVERY query ------------------------------------
@pytest.mark.parametrize("sql", QUERIES)
def test_no_condition_is_lost_or_invented(sql):
    before = naive(sql)
    after, _ = rewrite(before, CAT)
    assert sorted(map(str, all_predicates(before))) == sorted(map(str, all_predicates(after)))


@pytest.mark.parametrize("sql", QUERIES)
def test_same_tables_are_still_read(sql):
    before = naive(sql)
    after, _ = rewrite(before, CAT)
    scans = lambda p: sorted(n.alias for n in nodes(p) if isinstance(n, Scan))
    assert scans(before) == scans(after)


@pytest.mark.parametrize("sql", QUERIES)
def test_every_step_is_a_valid_plan(sql):
    _, steps = rewrite(naive(sql), CAT)
    assert [s.rule for s in steps] == [r.name for r in RULES]
    for s in steps:
        validate_plan(s.after, CAT)


@pytest.mark.parametrize("sql", QUERIES)
def test_rewriting_twice_changes_nothing(sql):
    once, _ = rewrite(naive(sql), CAT)
    twice, steps = rewrite(once, CAT)
    assert once == twice and not any(s.changed for s in steps)