import pytest

from optimizer.logical_plan import build_logical_plan
from optimizer.join_order import (JOIN_OPS, JoinOrderPlanner, connecting, find_join_block,
                                  flatten_joins, logical_order_text, order_text)
from optimizer.parser import parse_sql
from optimizer.physical_plan import PhysicalPlanner
from optimizer.rewrite_rules import rewrite
from tests.helpers import index, stats_catalog

SELECT = ("SELECT c.name, SUM(oi.quantity * oi.unit_price) AS revenue FROM {tables} "
          "WHERE c.id = o.customer_id AND o.id = oi.order_id AND oi.product_id = p.id "
          "AND c.city = 'Karachi' AND p.category = 'Books' AND o.order_date >= DATE '2024-01-01' "
          "GROUP BY c.name ORDER BY revenue DESC LIMIT 10")
GOOD = SELECT.format(tables="customers c, orders o, order_items oi, products p")
BAD = SELECT.format(tables="customers c, products p, orders o, order_items oi")   # c x p has no condition
WORST = SELECT.format(tables="order_items oi, customers c, orders o, products p")  # oi x c has no condition


def logical(sql, catalog):
    plan, _ = rewrite(build_logical_plan(parse_sql(sql, catalog)), catalog)
    return plan


def both(sql, catalog=None, **kw):
    catalog = catalog or stats_catalog()
    lg = logical(sql, catalog)
    fixed = PhysicalPlanner(catalog).plan(lg)
    planner = JoinOrderPlanner(catalog, **kw)
    return lg, fixed, planner.plan(lg), planner


def join_nodes(root):
    return [n for n in root.walk() if n.op in JOIN_OPS]


def leaf_aliases(root):
    return sorted(n.leaf.alias for n in root.walk() if n.leaf is not None)


# ---------------------------------------------------------------- helpers
def test_flatten_joins_returns_every_input_and_condition():
    lg = logical(GOOD, stats_catalog())
    leaves, preds = flatten_joins(find_join_block(lg))
    assert len(leaves) == 4 and len(preds) == 3


def test_connecting_picks_only_conditions_that_need_both_groups():
    lg = logical(GOOD, stats_catalog())
    _, preds = flatten_joins(find_join_block(lg))
    assert len(connecting(preds, {"c"}, {"o"})) == 1
    assert connecting(preds, {"c"}, {"p"}) == ()
    assert len(connecting(preds, {"c", "o"}, {"oi"})) == 1
    assert connecting(preds, {"c", "o"}, {"c", "o"}) == ()


# ---------------------------------------------------------------- the search result
def test_good_order_is_never_made_worse():
    _, fixed, best, _ = both(GOOD)
    assert best.cost <= fixed.cost + 1e-6


def test_bad_from_order_is_fixed():
    _, fixed, best, _ = both(BAD)
    assert best.cost < fixed.cost / 3


def test_worst_from_order_gets_thousands_of_times_cheaper():
    _, fixed, best, _ = both(WORST)
    assert best.cost < fixed.cost / 1000


def test_result_does_not_depend_on_the_order_written_in_from():
    costs = [both(sql)[2].cost for sql in (GOOD, BAD, WORST)]
    assert costs[0] == pytest.approx(costs[1]) == pytest.approx(costs[2])


def test_chosen_plan_has_no_cross_product():
    _, _, best, _ = both(WORST)
    assert all("no join condition" not in n.detail for n in join_nodes(best))


def test_every_table_appears_exactly_once():
    _, _, best, _ = both(BAD)
    assert leaf_aliases(best) == ["c", "o", "oi", "p"]


def test_every_join_condition_is_used_exactly_once():
    lg, _, best, _ = both(WORST)
    expected = sorted(str(p) for p in flatten_joins(find_join_block(lg))[1])
    used = []
    for n in join_nodes(best):
        used += [str(p) for p in n.logical.predicates]
    assert sorted(used) == expected


def test_dp_is_at_least_as_good_as_every_left_deep_order():
    lg, _, best, planner = both(BAD)
    ordered = planner.left_deep_costs(lg)
    assert ordered
    assert join_nodes(best)[0].cost <= ordered[0][1] + 1e-6      # compare the join part only


def test_dp_beats_or_equals_greedy():
    _, _, dp, _ = both(BAD)
    _, _, greedy, planner = both(BAD, max_dp_tables=3)
    assert planner.searches[0].method == "greedy"
    assert dp.cost <= greedy.cost + 1e-6
    assert leaf_aliases(greedy) == ["c", "o", "oi", "p"]


def test_search_statistics_are_reported():
    _, _, _, planner = both(GOOD)
    s = planner.searches[0]
    assert s.method == "dynamic programming" and s.tables == 4
    assert s.groups_solved == 11            # 6 pairs + 4 triples + 1 group of four
    assert s.joins_costed > 0 and s.top_splits


def test_two_tables_need_no_search():
    cat = stats_catalog()
    lg = logical("SELECT c.name FROM customers c, orders o WHERE c.id = o.customer_id", cat)
    planner = JoinOrderPlanner(cat)
    best = planner.plan(lg)
    assert planner.searches == []
    assert best.cost == pytest.approx(PhysicalPlanner(cat).plan(lg).cost)


def test_single_table_query_still_works():
    cat = stats_catalog()
    best = JoinOrderPlanner(cat).plan(logical("SELECT o.id FROM orders o WHERE o.id = 5", cat))
    assert best.op == "Project"


def test_join_on_syntax_is_planned_too():
    cat = stats_catalog()
    lg = logical("SELECT c.name FROM customers c JOIN orders o ON c.id = o.customer_id "
                 "JOIN order_items oi ON o.id = oi.order_id", cat)
    best = JoinOrderPlanner(cat).plan(lg)
    assert leaf_aliases(best) == ["c", "o", "oi"]


def test_disconnected_query_falls_back_to_a_cross_product():
    cat = stats_catalog()
    lg = logical("SELECT c.name FROM customers c, products p, orders o WHERE c.id = o.customer_id", cat)
    best = JoinOrderPlanner(cat).plan(lg)
    assert leaf_aliases(best) == ["c", "o", "p"]
    assert any("no join condition" in n.detail for n in join_nodes(best))


def test_with_indexes_one_customer_query_uses_index_nested_loops():
    cat = stats_catalog([index("orders", "customer_id"), index("order_items", "order_id")])
    sql = ("SELECT p.name, oi.quantity FROM order_items oi, products p, orders o, customers c "
           "WHERE c.id = o.customer_id AND o.id = oi.order_id AND oi.product_id = p.id AND c.id = 42")
    _, fixed, best, _ = both(sql, cat)
    assert [n.op for n in best.walk()].count("IndexNestedLoop") == 2
    assert best.cost < fixed.cost / 100


def test_order_text_and_logical_order_text():
    lg, _, best, _ = both(WORST)
    assert logical_order_text(find_join_block(lg)) == "(((oi JOIN c) JOIN o) JOIN p)"
    top = next(n for n in best.walk() if n.op in JOIN_OPS)
    text = order_text(top)
    for alias in ("c", "o", "oi", "p"):
        assert alias in text
    text.encode("ascii")


def test_left_deep_costs_are_sorted_and_connected_only():
    lg, _, _, planner = both(BAD)
    costs = [c for _, c in planner.left_deep_costs(lg)]
    assert costs == sorted(costs) and len(costs) == 4