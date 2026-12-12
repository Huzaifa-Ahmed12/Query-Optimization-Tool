import pytest

from optimizer.logical_plan import build_logical_plan
from optimizer.parser import parse_sql
from optimizer.physical_plan import PhysicalPlanner
from optimizer.rewrite_rules import rewrite
from tests.helpers import index, stats_catalog

BIG = """
SELECT c.name, SUM(oi.quantity * oi.unit_price) AS revenue
FROM customers c, orders o, order_items oi, products p
WHERE c.id = o.customer_id AND o.id = oi.order_id AND oi.product_id = p.id
  AND c.city = 'Karachi' AND p.category = 'Books' AND o.order_date >= DATE '2024-01-01'
GROUP BY c.name ORDER BY revenue DESC LIMIT 10
"""


def plan(sql, catalog=None, rewritten=True):
    catalog = catalog or stats_catalog()
    logical = build_logical_plan(parse_sql(sql, catalog))
    if rewritten:
        logical, _ = rewrite(logical, catalog)
    return PhysicalPlanner(catalog).plan(logical)


def ops(node):
    return [n.op for n in node.walk()]


def test_big_joins_use_hash_join_not_nested_loop():
    found = ops(plan(BIG))
    assert found.count("HashJoin") == 3
    assert "BlockNestedLoop" not in found


def test_every_scan_is_sequential_when_no_useful_index_exists():
    found = ops(plan(BIG))
    assert found.count("SeqScan") == 4 and "IndexScan" not in found


def test_primary_key_lookup_uses_the_index():
    root = plan("SELECT o.total FROM orders o WHERE o.id = 12345")
    assert "IndexScan" in ops(root) and "SeqScan" not in ops(root)
    assert root.rows == pytest.approx(1.0)


def test_large_range_ignores_the_index():
    cat = stats_catalog([index("orders", "order_date")])
    root = plan("SELECT o.id FROM orders o WHERE o.order_date >= DATE '2024-01-01'", cat)
    assert "SeqScan" in ops(root)


def test_selective_range_uses_the_index():
    cat = stats_catalog([index("orders", "order_date")])
    root = plan("SELECT o.id FROM orders o WHERE o.order_date = DATE '2024-03-01'", cat)
    assert "IndexScan" in ops(root)


def test_index_nested_loop_when_outer_side_is_one_row():
    cat = stats_catalog([index("orders", "customer_id")])
    root = plan("SELECT o.id FROM customers c JOIN orders o ON c.id = o.customer_id WHERE c.id = 42", cat)
    assert "IndexNestedLoop" in ops(root)


def test_hash_join_when_outer_side_is_large_even_with_index():
    cat = stats_catalog([index("orders", "customer_id")])
    root = plan("SELECT o.id FROM customers c JOIN orders o ON c.id = o.customer_id", cat)
    assert "HashJoin" in ops(root) and "IndexNestedLoop" not in ops(root)


def test_non_equi_join_can_only_use_nested_loop():
    root = plan("SELECT o.id FROM orders o, order_items oi WHERE o.total > oi.unit_price")
    assert "BlockNestedLoop" in ops(root) and "HashJoin" not in ops(root)


def test_alternatives_are_recorded_and_cheapest_is_chosen():
    root = plan(BIG)
    for node in root.walk():
        if node.alternatives:
            assert node.cost <= min(c for _, c in node.alternatives) + 1e-6 or node.op == "IndexLookup"


def test_rewriting_makes_the_plan_far_cheaper():
    assert plan(BIG, rewritten=True).cost < plan(BIG, rewritten=False).cost / 1e6


def test_costs_are_cumulative():
    root = plan(BIG)
    for node in root.walk():
        assert node.cost >= max((c.cost for c in node.children), default=0.0)


def test_limit_caps_rows_and_group_by_estimates_groups():
    root = plan(BIG)
    assert root.op == "Limit" and root.rows == 10
    agg = [n for n in root.walk() if n.op == "HashAggregate"][0]
    assert 1 <= agg.rows <= agg.children[0].rows


def test_pretty_is_ascii_and_shows_alternatives():
    text = plan(BIG).pretty(show_alternatives=True)
    text.encode("ascii")
    assert "considered" in text and "HashJoin" in text


def test_planner_refuses_a_catalog_without_statistics():
    from optimizer.catalog import demo_catalog
    cat = demo_catalog()
    logical = build_logical_plan(parse_sql("SELECT c.name FROM customers c", cat))
    with pytest.raises(ValueError):
        PhysicalPlanner(cat).plan(logical)