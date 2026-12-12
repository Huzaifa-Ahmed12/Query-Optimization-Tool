import json

import pytest

from optimizer.explain import (build_explain, count, cond, explain, num, render_json, render_text,
                               startup_cost)
from optimizer.join_order import JoinOrderPlanner
from optimizer.logical_plan import build_logical_plan
from optimizer.parser import parse_sql
from optimizer.physical_plan import PhysicalPlanner
from optimizer.rewrite_rules import rewrite
from tests.helpers import index, stats_catalog

BIG = ("SELECT c.name, SUM(oi.quantity * oi.unit_price) AS revenue "
       "FROM customers c, orders o, order_items oi, products p "
       "WHERE c.id = o.customer_id AND o.id = oi.order_id AND oi.product_id = p.id "
       "AND c.city = 'Karachi' AND p.category = 'Books' AND o.order_date >= DATE '2024-01-01' "
       "GROUP BY c.name ORDER BY revenue DESC LIMIT 10")
ONE_CUSTOMER = ("SELECT o.id, o.total FROM customers c JOIN orders o ON c.id = o.customer_id "
                "WHERE c.id = 42")


def best_plan(sql, catalog=None):
    catalog = catalog or stats_catalog()
    logical, _ = rewrite(build_logical_plan(parse_sql(sql, catalog)), catalog)
    return JoinOrderPlanner(catalog).plan(logical)


def naive_plan(sql):
    catalog = stats_catalog()
    return PhysicalPlanner(catalog).plan(build_logical_plan(parse_sql(sql, catalog)))


def lines_of(text):
    return text.splitlines()


# ---------------------------------------------------------------- formatting helpers
def test_number_formats_look_like_postgres():
    assert num(12155.0) == "12155.00"
    assert count(166666.67) == "166667"
    assert num(1.03e19) == "1.03e+19"


def test_cond_wraps_each_predicate():
    plan = best_plan("SELECT c.name FROM customers c WHERE c.city = 'Karachi' AND c.id > 5")
    leaf = next(n for n in plan.walk() if n.leaf)
    assert cond(leaf.leaf.filters) == "((c.city = 'Karachi') AND (c.id > 5))"
    assert cond(leaf.leaf.filters[:1]) == "(c.city = 'Karachi')"


# ---------------------------------------------------------------- text output
def test_text_has_the_expected_node_names_and_conditions():
    text = explain(best_plan(BIG))
    for expected in ("Limit  (cost=", "Sort Key: revenue DESC", "HashAggregate", "Group Key: c.name",
                     "Hash Join", "Hash Cond: (oi.product_id = p.id)", "->  Hash  (cost=",
                     "Seq Scan on orders o", "Filter: (o.order_date >= '2024-01-01')",
                     "Seq Scan on customers c", "Filter: (c.city = 'Karachi')"):
        assert expected in text, expected


def test_project_node_is_not_shown():
    assert "Project" not in explain(best_plan(ONE_CUSTOMER))


def test_text_is_ascii_only():
    explain(best_plan(BIG), verbose=True).encode("ascii")


def test_indentation_follows_postgres_style():
    out = lines_of(explain(best_plan(BIG)))
    assert not out[0].startswith(" ")                         # root has no arrow
    assert out[1].startswith("  ->  ")                       # first child is indented by 2
    arrows = [len(l) - len(l.lstrip(" ")) for l in out if l.lstrip().startswith("->")]
    assert arrows[0] == 2 and all(a % 2 == 0 for a in arrows)
    assert max(arrows) > 2                                    # deeper levels are indented more


def test_every_node_line_has_cost_rows_and_width():
    for line in lines_of(explain(best_plan(BIG))):
        if "(cost=" in line:
            assert " rows=" in line and " width=" in line


def test_hash_join_has_a_hash_child_with_the_build_side():
    tree = build_explain(best_plan("SELECT c.name FROM customers c, orders o WHERE c.id = o.customer_id"))
    assert tree.name == "Hash Join"
    assert [c.name for c in tree.children][1] == "Hash"
    hash_node = tree.children[1]
    inner = hash_node.children[0]
    assert hash_node.rows == inner.rows and hash_node.startup == hash_node.total == inner.total


def test_nested_loop_shows_join_filter_for_non_equi_join():
    text = explain(best_plan("SELECT o.id FROM orders o, order_items oi WHERE o.total > oi.unit_price"))
    assert "Nested Loop" in text and "Join Filter: (o.total > oi.unit_price)" in text


def test_index_scan_shows_index_name_and_condition():
    cat = stats_catalog([index("orders", "order_date")])
    text = explain(best_plan("SELECT o.id FROM orders o WHERE o.order_date = DATE '2024-03-01' AND o.total > 10", cat))
    assert "Index Scan using idx_orders_order_date on orders o" in text
    assert "Index Cond: (o.order_date = '2024-03-01')" in text
    assert "Filter: (o.total > 10)" in text


def test_index_nested_loop_shows_inner_index_scan_with_join_condition():
    cat = stats_catalog([index("orders", "customer_id")])
    text = explain(best_plan(ONE_CUSTOMER, cat))
    assert "Nested Loop" in text
    assert "Index Scan using customers_pkey on customers c" in text
    assert "Index Scan using idx_orders_customer_id on orders o" in text
    assert "Index Cond: (c.id = o.customer_id)" in text


def test_verbose_adds_output_lines():
    plain = explain(best_plan(BIG))
    verbose = explain(best_plan(BIG), verbose=True)
    assert "Output:" not in plain and verbose.count("Output:") >= 4


def test_actual_rows_are_shown_when_available():
    plan = best_plan(ONE_CUSTOMER)
    for node in plan.walk():
        node.actual_rows = 7.0
    text = explain(plan)
    assert "actual rows=7" in text and "estimate off by" in text


def test_naive_plan_can_be_explained():
    text = explain(naive_plan(BIG))
    assert "Filter  (cost=" in text and "Nested Loop" in text and "e+" in text


# ---------------------------------------------------------------- startup cost
def test_startup_cost_rules():
    plan = best_plan(BIG)
    for node in plan.walk():
        assert 0.0 <= startup_cost(node) <= node.cost + 1e-9
        if node.op in ("SeqScan", "IndexScan"):
            assert startup_cost(node) == 0.0
        if node.op in ("Sort", "HashAggregate", "Aggregate"):
            assert startup_cost(node) == pytest.approx(node.cost)
        if node.op == "HashJoin":
            assert startup_cost(node) >= node.children[1].cost


def test_explain_total_cost_equals_plan_cost():
    plan = best_plan(BIG)
    tree = build_explain(plan)
    assert tree.total == pytest.approx(plan.cost)


# ---------------------------------------------------------------- json
def test_json_is_valid_and_nested():
    data = json.loads(explain(best_plan(BIG), "json"))
    root = data[0]["Plan"]
    assert root["Node Type"] == "Limit" and root["Plans"]
    assert root["Total Cost"] == pytest.approx(best_plan(BIG).cost, abs=0.01)

    def find(node, kind, found):
        if node["Node Type"] == kind:
            found.append(node)
        for child in node.get("Plans", []):
            find(child, kind, found)
        return found

    seq = find(root, "Seq Scan", [])
    assert len(seq) == 4 and all("Relation Name" in n and "Alias" in n for n in seq)
    assert find(root, "Hash Join", [])[0]["Hash Cond"].startswith("(")


def test_json_and_text_describe_the_same_tree():
    tree = build_explain(best_plan(BIG))
    assert render_text(tree).count("Seq Scan") == render_json(tree).count('"Seq Scan"') == 4