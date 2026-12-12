import re

import pytest
import sqlglot

from optimizer.join_order import JOIN_OPS, JoinOrderPlanner, find_join_block
from optimizer.logical_plan import build_logical_plan
from optimizer.parser import parse_sql
from optimizer.rewrite_rules import rewrite
from optimizer.sqlgen import join_tree_sql, naive_sql, ordered_sql
from tests.helpers import stats_catalog

CAT = stats_catalog()
SELECT = ("SELECT c.name, SUM(oi.quantity * oi.unit_price) AS revenue FROM {tables} "
          "WHERE c.id = o.customer_id AND o.id = oi.order_id AND oi.product_id = p.id "
          "AND c.city = 'Karachi' AND p.category = 'Books' AND o.order_date >= DATE '2024-01-01' "
          "GROUP BY c.name ORDER BY revenue DESC LIMIT 10")
GOOD = SELECT.format(tables="customers c, orders o, order_items oi, products p")
WORST = SELECT.format(tables="order_items oi, customers c, orders o, products p")


def parts(sql):
    query = parse_sql(sql, CAT)
    rewritten, _ = rewrite(build_logical_plan(query), CAT)
    best = JoinOrderPlanner(CAT).plan(rewritten)
    top = next(n for n in best.walk() if n.op in JOIN_OPS)
    return query, find_join_block(rewritten), top.logical


def from_clause(sql):
    return sql.split("\nFROM ")[1].split("\nWHERE")[0].split("\nGROUP")[0]


def test_every_generated_statement_is_valid_postgres_sql():
    query, written, chosen = parts(WORST)
    for sql in (naive_sql(query), ordered_sql(query, written), ordered_sql(query, chosen)):
        sqlglot.parse_one(sql, read="postgres")


def test_naive_sql_is_cross_joins_with_one_opaque_filter():
    query, _, _ = parts(WORST)
    sql = naive_sql(query)
    assert from_clause(sql) == ("order_items AS oi CROSS JOIN customers AS c CROSS JOIN orders AS o "
                                "CROSS JOIN products AS p")
    assert sql.count("CASE WHEN") == 1 and "THEN TRUE ELSE FALSE END" in sql
    assert " ON " not in sql


def test_written_sql_keeps_the_from_order_and_moves_conditions_into_joins():
    query, written, _ = parts(WORST)
    sql = ordered_sql(query, written)
    fc = from_clause(sql)
    assert fc.index("order_items") < fc.index("customers") < fc.index("orders AS o") < fc.index("products")
    assert "CROSS JOIN" in fc                                   # oi and c have no condition between them
    assert fc.count(" ON ") == 2
    where = sql.split("\nWHERE ")[1].split("\nGROUP")[0]
    assert "c.city = 'Karachi'" in where and "c.id = o.customer_id" not in where


def test_optimized_sql_has_no_cross_join_and_all_conditions_once():
    query, _, chosen = parts(WORST)
    sql = ordered_sql(query, chosen)
    assert "CROSS JOIN" not in sql
    for cond in ("c.id = o.customer_id", "o.id = oi.order_id", "oi.product_id = p.id"):
        assert sql.count(cond) == 1
    for cond in ("c.city = 'Karachi'", "p.category = 'Books'", "o.order_date >= '2024-01-01'"):
        assert sql.count(cond) == 1


def test_select_group_order_limit_are_kept():
    query, _, chosen = parts(GOOD)
    for sql in (naive_sql(query), ordered_sql(query, chosen)):
        assert sql.startswith("SELECT c.name, SUM(oi.quantity * oi.unit_price) AS revenue")
        assert "GROUP BY c.name" in sql and "ORDER BY revenue DESC" in sql and sql.endswith("LIMIT 10")


def test_single_table_query_without_join_tree():
    query = parse_sql("SELECT o.id FROM orders o WHERE o.id = 5 AND o.total > 3", CAT)
    sql = ordered_sql(query, None)
    assert "FROM orders AS o" in sql and "o.id = 5 AND o.total > 3" in sql


def test_quotes_in_text_literals_are_escaped():
    query = parse_sql("SELECT c.id FROM customers c WHERE c.name = 'O''Brien'", CAT)
    sql = ordered_sql(query, None)
    assert "'O''Brien'" in sql
    sqlglot.parse_one(sql, read="postgres")


def test_join_tree_sql_parenthesises_every_join():
    _, _, chosen = parts(GOOD)
    text = join_tree_sql(chosen)
    assert text.startswith("(") and text.endswith(")")
    assert text.count("(") == text.count(")")
    assert len(re.findall(r" JOIN ", text)) == 3