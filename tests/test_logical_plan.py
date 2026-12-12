import pytest

from optimizer.ast_nodes import ColumnRef, Predicate
from optimizer.catalog import demo_catalog
from optimizer.logical_plan import (Aggregate, Filter, Join, Limit, PlanError, Project,
                                    Prune, Scan, Sort, all_predicates, build_logical_plan,
                                    validate_plan)
from optimizer.parser import parse_sql

CAT = demo_catalog()

BIG = """
SELECT c.name, SUM(oi.quantity * oi.unit_price) AS revenue
FROM customers c, orders o, order_items oi, products p
WHERE c.id = o.customer_id AND o.id = oi.order_id AND oi.product_id = p.id
  AND c.city = 'Karachi' AND p.category = 'Books' AND o.order_date >= DATE '2024-01-01'
GROUP BY c.name ORDER BY revenue DESC LIMIT 10
"""


def plan_of(sql):
    return build_logical_plan(parse_sql(sql, CAT))


def test_naive_plan_shape():
    plan = plan_of(BIG)
    assert isinstance(plan, Limit) and plan.count == 10
    sort = plan.child
    assert isinstance(sort, Sort)
    agg = sort.child
    assert isinstance(agg, Aggregate)
    filt = agg.child
    assert isinstance(filt, Filter) and len(filt.predicates) == 6
    # three cross joins, left-deep, in FROM order
    top = filt.child
    assert isinstance(top, Join) and not top.predicates
    assert isinstance(top.right, Scan) and top.right.alias == "p"
    assert isinstance(top.left.left, Join) and top.left.left.left.alias == "c"


def test_single_table_plan_has_no_join():
    plan = plan_of("SELECT c.name FROM customers c WHERE c.city = 'X'")
    assert isinstance(plan, Project)
    assert isinstance(plan.child, Filter) and isinstance(plan.child.child, Scan)


def test_query_without_where_has_no_filter():
    plan = plan_of("SELECT c.name FROM customers c")
    assert isinstance(plan.child, Scan)


def test_aggregate_without_group_by():
    plan = plan_of("SELECT COUNT(*) FROM orders o")
    assert isinstance(plan, Aggregate) and plan.group_by == ()


def test_aliases_and_all_predicates():
    plan = plan_of(BIG)
    assert plan.aliases() == {"c", "o", "oi", "p"}
    assert len(all_predicates(plan)) == 6


def test_pretty_is_ascii_and_indented():
    text = plan_of(BIG).pretty()
    text.encode("ascii")                       # must print on any Windows console
    assert text.splitlines()[0] == "Limit 10"
    assert "-> Scan customers AS c" in text


def test_validate_accepts_naive_plan():
    validate_plan(plan_of(BIG), CAT)


def test_validate_rejects_missing_column():
    # a Prune that dropped c.city, followed by a Filter that still needs it
    scan = Scan("customers", "c")
    pruned = Prune(scan, (ColumnRef("c", "name"),))
    bad = Filter(pruned, (Predicate(ColumnRef("c", "city"), "=", None),))
    with pytest.raises(PlanError):
        validate_plan(bad, CAT)


def test_validate_rejects_duplicate_alias_in_join():
    bad = Join(Scan("customers", "c"), Scan("orders", "c"), ())
    with pytest.raises(PlanError):
        validate_plan(bad, CAT)