import pytest

from optimizer.ast_nodes import ColumnRef, Literal, Predicate
from optimizer.cardinality import Estimator, to_number
from tests.helpers import stats_catalog

CAT = stats_catalog()
EST = Estimator(CAT, {"c": "customers", "o": "orders", "oi": "order_items", "p": "products"})


def col(alias, name):
    return ColumnRef(alias, name)


def pred(alias, name, op, right=None):
    return Predicate(col(alias, name), op, right)


def test_to_number():
    assert to_number(5, "integer") == 5.0
    assert to_number("2024-01-02", "date") - to_number("2024-01-01", "date") == 1
    assert to_number("abc", "character varying") is None
    assert to_number("12", "integer") == 12.0


def test_equality_is_one_over_distinct():
    assert EST.selectivity(pred("c", "city", "=", Literal("Karachi"))) == pytest.approx(1 / 20)


def test_equality_outside_min_max_is_impossible():
    assert EST.selectivity(pred("o", "id", "=", Literal(10_000_000))) == 0.0


def test_not_equal():
    assert EST.selectivity(pred("c", "city", "<>", Literal("Karachi"))) == pytest.approx(19 / 20)


def test_in_list():
    sel = EST.selectivity(pred("c", "city", "IN", (Literal("A"), Literal("B"), Literal("C"))))
    assert sel == pytest.approx(3 / 20)


def test_numeric_range_interpolates_between_min_and_max():
    sel = EST.selectivity(pred("o", "id", "<=", Literal(250_000)))
    assert sel == pytest.approx((250_000 - 1) / (500_000 - 1))


def test_date_range():
    sel = EST.selectivity(pred("o", "order_date", ">=", Literal("2024-01-01")))
    assert sel == pytest.approx(365 / 1095, rel=0.01)


def test_between():
    sel = EST.selectivity(pred("p", "price", "BETWEEN", (Literal(100), Literal(200))))
    assert sel == pytest.approx(100 / (614.56 - 2.84))


def test_range_on_text_falls_back_to_default():
    assert EST.selectivity(pred("c", "city", ">", Literal("M"))) == pytest.approx(1 / 3)


def test_like_guesses():
    assert EST.selectivity(pred("c", "name", "LIKE", Literal("Cust%"))) == pytest.approx(0.1)
    assert EST.selectivity(pred("c", "name", "LIKE", Literal("%ust"))) == pytest.approx(0.25)
    assert EST.selectivity(pred("c", "city", "LIKE", Literal("Karachi"))) == pytest.approx(1 / 20)


def test_scan_and_filter_rows():
    base = EST.scan("customers", "c")
    assert base.rows == 100_000
    out = EST.filter(base, [pred("c", "city", "=", Literal("Karachi"))])
    assert out.rows == pytest.approx(5_000)
    assert out.distinct[col("c", "city")] == 1


def test_independent_conditions_multiply():
    base = EST.scan("customers", "c")
    out = EST.filter(base, [pred("c", "city", "=", Literal("Karachi")),
                            pred("c", "signup_date", ">=", Literal("2021-07-01"))])
    one = EST.filter(base, [pred("c", "city", "=", Literal("Karachi"))])
    assert out.rows < one.rows


def test_rows_never_drop_below_one():
    out = EST.filter(EST.scan("orders", "o"), [pred("o", "id", "=", Literal(10_000_000))])
    assert out.rows == 1.0


def test_distinct_values_never_exceed_rows():
    out = EST.filter(EST.scan("customers", "c"), [pred("c", "city", "=", Literal("Karachi"))])
    assert all(v <= out.rows for v in out.distinct.values())


def test_join_estimate_formula():
    c, o = EST.scan("customers", "c"), EST.scan("orders", "o")
    join = Predicate(col("c", "id"), "=", col("o", "customer_id"))
    out = EST.join(c, o, [join])
    assert out.rows == pytest.approx(100_000 * 500_000 / max(100_000, 92_264))   # = 500,000
    assert len(out.columns) == 8


def test_filtered_join_estimate_uses_smaller_distinct_count():
    c = EST.filter(EST.scan("customers", "c"), [pred("c", "city", "=", Literal("Karachi"))])
    o = EST.scan("orders", "o")
    out = EST.join(c, o, [Predicate(col("c", "id"), "=", col("o", "customer_id"))])
    assert out.rows == pytest.approx(5_000 * 500_000 / 92_264)


def test_cross_product_has_no_selectivity():
    out = EST.join(EST.scan("customers", "c"), EST.scan("products", "p"), [])
    assert out.rows == 100_000 * 5_000


def test_width_shrinks_after_restrict():
    base = EST.scan("customers", "c")
    narrow = base.restrict([col("c", "id")])
    assert narrow.width < base.width