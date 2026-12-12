import pytest

from optimizer.ast_nodes import ColumnRef, Literal
from optimizer.catalog import demo_catalog
from optimizer.parser import SQLValidationError, UnsupportedSQLError, parse_sql

CAT = demo_catalog()

BIG = """
SELECT c.name, SUM(oi.quantity * oi.unit_price) AS revenue
FROM customers c
JOIN orders o ON c.id = o.customer_id
JOIN order_items oi ON o.id = oi.order_id
JOIN products p ON oi.product_id = p.id
WHERE c.city = 'Karachi' AND p.category = 'Books' AND o.order_date >= DATE '2024-01-01'
GROUP BY c.name
ORDER BY revenue DESC
LIMIT 10
"""


def test_tables_and_aliases():
    q = parse_sql(BIG, CAT)
    assert [(t.name, t.alias) for t in q.tables] == [
        ("customers", "c"), ("orders", "o"), ("order_items", "oi"), ("products", "p")]


def test_join_and_filter_split():
    q = parse_sql(BIG, CAT)
    assert len(q.join_predicates) == 3
    assert {str(p) for p in q.predicates if p.is_filter} == {
        "c.city = 'Karachi'", "p.category = 'Books'", "o.order_date >= '2024-01-01'"}
    assert not q.warnings


def test_comma_join_gives_same_predicates():
    q = parse_sql("SELECT c.name FROM customers c, orders o WHERE c.id = o.customer_id AND c.city = 'X'", CAT)
    assert len(q.join_predicates) == 1 and len(q.filters_for("c")) == 1


def test_group_order_limit():
    q = parse_sql(BIG, CAT)
    assert q.group_by == [ColumnRef("c", "name")]
    assert q.order_by[0].descending and q.order_by[0].refers_to_alias
    assert q.limit == 10
    assert q.select[1].kind == "aggregate" and q.select[1].func == "SUM"
    assert q.select[1].columns == (ColumnRef("oi", "quantity"), ColumnRef("oi", "unit_price"))


def test_unqualified_column_is_resolved():
    q = parse_sql("SELECT city FROM customers WHERE signup_date > '2020-01-01'", CAT)
    assert q.select[0].columns == (ColumnRef("customers", "city"),)


def test_literal_on_left_is_flipped():
    q = parse_sql("SELECT o.id FROM orders o WHERE 100 < o.total", CAT)
    p = q.predicates[0]
    assert (p.left, p.op, p.right) == (ColumnRef("o", "total"), ">", Literal(100))


def test_in_between_like_isnull():
    q = parse_sql("""SELECT c.id FROM customers c
        WHERE c.city IN ('A','B') AND c.id BETWEEN 1 AND 50 AND c.name LIKE 'A%' AND c.signup_date IS NULL""", CAT)
    assert [p.op for p in q.predicates] == ["IN", "BETWEEN", "LIKE", "IS NULL"]


def test_star_expands():
    q = parse_sql("SELECT * FROM products", CAT)
    assert len(q.select) == 4


def test_required_columns():
    q = parse_sql("SELECT c.name FROM customers c JOIN orders o ON c.id = o.customer_id WHERE o.total > 5", CAT)
    need = q.required_columns()
    assert need["c"] == {"name", "id"} and need["o"] == {"customer_id", "total"}


def test_cross_product_warning():
    q = parse_sql("SELECT c.name FROM customers c, products p", CAT)
    assert q.warnings


@pytest.mark.parametrize("sql", [
    "SELECT c.id FROM customers c WHERE c.id IN (SELECT customer_id FROM orders)",
    "SELECT c.id FROM customers c LEFT JOIN orders o ON c.id = o.customer_id",
    "SELECT c.id FROM customers c WHERE c.city = 'A' OR c.city = 'B'",
    "SELECT c.city FROM customers c GROUP BY c.city HAVING COUNT(*) > 1",
    "SELECT DISTINCT c.city FROM customers c",
])
def test_unsupported(sql):
    with pytest.raises(UnsupportedSQLError):
        parse_sql(sql, CAT)


@pytest.mark.parametrize("sql", [
    "SELECT x FROM nope",
    "SELECT c.nope FROM customers c",
    "SELECT id FROM customers c JOIN orders o ON c.id = o.customer_id",   # ambiguous id
    "SELECT c.name, COUNT(*) FROM customers c",                          # name not grouped
    "SELEC c.name FROM customers c",
    "SELECT c.name FROM customers c, orders c",                          # duplicate alias
])
def test_invalid(sql):
    with pytest.raises(SQLValidationError):
        parse_sql(sql, CAT)