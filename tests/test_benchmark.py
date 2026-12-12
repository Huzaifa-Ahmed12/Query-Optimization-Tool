import json
import os
from decimal import Decimal

import pytest

from optimizer.benchmark import (Outcome, Variant, build_variants, digest_rows, format_report,
                                 markdown_table, run_benchmark, to_json)
from optimizer.catalog import Catalog
from optimizer.parser import parse_sql
from tests.helpers import stats_catalog

CAT = stats_catalog()
WORST = ("SELECT c.name, SUM(oi.quantity * oi.unit_price) AS revenue "
         "FROM order_items oi, customers c, orders o, products p "
         "WHERE c.id = o.customer_id AND o.id = oi.order_id AND oi.product_id = p.id "
         "AND c.city = 'Karachi' AND p.category = 'Books' AND o.order_date >= DATE '2024-01-01' "
         "GROUP BY c.name ORDER BY revenue DESC LIMIT 10")


def make(key, est=None, times=(), timed_out=False, digest="abc", rows=10, timeout=60.0):
    v = Variant(key, key, "SELECT 1", {}, est, timeout)
    return Outcome(v, list(times), timed_out, None, rows, digest, 100.0)


# ---------------------------------------------------------------- building the versions
def test_four_versions_in_the_expected_order():
    variants = build_variants(parse_sql(WORST, CAT), CAT)
    assert [v.key for v in variants] == ["naive", "as_written", "optimized", "postgresql"]


def test_naive_can_be_left_out():
    variants = build_variants(parse_sql(WORST, CAT), CAT, include_naive=False)
    assert [v.key for v in variants] == ["as_written", "optimized", "postgresql"]


def test_estimated_costs_fall_from_naive_to_optimized():
    v = {x.key: x for x in build_variants(parse_sql(WORST, CAT), CAT)}
    assert v["naive"].est_cost > v["as_written"].est_cost > v["optimized"].est_cost
    assert v["postgresql"].est_cost is None


def test_join_order_is_pinned_only_for_the_versions_that_need_it():
    v = {x.key: x for x in build_variants(parse_sql(WORST, CAT), CAT)}
    for key in ("naive", "as_written", "optimized"):
        assert v[key].settings["join_collapse_limit"] == 1
    assert v["postgresql"].settings == {}
    assert v["postgresql"].sql.startswith("SELECT c.name")          # the original query text


def test_timeouts_are_applied_per_version():
    v = {x.key: x for x in build_variants(parse_sql(WORST, CAT), CAT, timeout=30, naive_timeout=5)}
    assert v["naive"].timeout == 5 and v["optimized"].timeout == 30


# ---------------------------------------------------------------- result digest
def test_digest_ignores_row_order_and_rounds_numbers():
    a = [("x", Decimal("1.50000")), ("y", 2.00001)]
    b = [("y", 2.000011), ("x", Decimal("1.5"))]
    assert digest_rows(a) == digest_rows(b)


def test_digest_detects_different_rows():
    assert digest_rows([("x", 1)]) != digest_rows([("x", 2)])
    assert digest_rows([("x", 1)])[0] == 1


# ---------------------------------------------------------------- report
def test_report_shows_timeout_and_ratios():
    outcomes = [make("naive", 1e19, timed_out=True, timeout=15),
                make("as_written", 1e8, timed_out=True, timeout=60),
                make("optimized", 4e4, times=[0.2, 0.22, 0.21]),
                make("postgresql", None, times=[0.1, 0.1, 0.1])]
    text = format_report(outcomes, 3, False, "PostgreSQL 17.0")
    assert "timed out" in text
    assert "at least 286x slower" in text            # 60 s limit / 0.21 s median
    assert "at least 71x slower" in text             # 15 s limit / 0.21 s median
    assert "1.0x (reference)" in text
    assert "2.1x faster" in text                     # PostgreSQL: 0.1 s against 0.21 s
    assert "Result check: all 2 finished versions returned the same 10 rows" in text
    assert "PostgreSQL 17.0" in text


def test_report_warns_when_results_differ():
    outcomes = [make("optimized", 1.0, times=[0.2], digest="aaa"), make("postgresql", None, times=[0.2], digest="bbb")]
    assert "WARNING" in format_report(outcomes, 1, False)


def test_equal_times_give_equal_bars():
    outcomes = [make("as_written", 1.0, times=[0.19]), make("optimized", 1.0, times=[0.191]),
                make("postgresql", None, times=[0.185])]
    bars = [l.strip() for l in format_report(outcomes, 3, False).splitlines() if set(l.strip()) <= {"#", ">"} and l.strip()]
    assert len({len(b) for b in bars}) <= 2 and min(len(b) for b in bars) > 10


def test_markdown_and_json_contain_every_version():
    outcomes = [make("optimized", 4e4, times=[0.2]), make("postgresql", None, times=[0.1])]
    md = markdown_table(outcomes)
    assert md.count("\n") == 3 and md.startswith("| Version")
    data = json.loads(to_json(outcomes, "SELECT 1", 3, False, "PostgreSQL 17"))
    assert [v["key"] for v in data["versions"]] == ["optimized", "postgresql"]
    assert data["versions"][0]["median_seconds"] == pytest.approx(0.2)


# ---------------------------------------------------------------- needs a real database
@pytest.mark.skipif(not os.environ.get("OPT_TEST_DSN"), reason="set OPT_TEST_DSN to test against PostgreSQL")
def test_all_finished_versions_return_the_same_rows_on_postgresql():
    dsn = os.environ["OPT_TEST_DSN"]
    catalog = Catalog.from_postgres(dsn, with_stats=True)
    sql = ("SELECT c.city, COUNT(*) AS n FROM customers c, orders o "
           "WHERE c.id = o.customer_id AND o.order_date >= DATE '2024-12-01' GROUP BY c.city")
    variants = build_variants(parse_sql(sql, catalog), catalog, timeout=60, naive_timeout=1)
    outcomes = {o.variant.key: o for o in run_benchmark(dsn, variants, repeats=1)}
    assert outcomes["naive"].timed_out                                   # 100000 x 500000 rows, not finished in 1 s
    finished = [o for o in outcomes.values() if o.finished]
    assert {o.variant.key for o in finished} == {"as_written", "optimized", "postgresql"}
    assert len({o.digest for o in finished}) == 1 and finished[0].rows == 20