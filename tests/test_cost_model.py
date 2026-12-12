import pytest

from optimizer.cost_model import (DEFAULT_PARAMS as P, aggregate_cost, block_nested_loop_cost,
                                  cardenas, hash_join_cost, index_height,
                                  index_nested_loop_cost, index_scan_cost, pages_for,
                                  seq_scan_cost, sort_cost)


def test_pages_for():
    assert pages_for(1, 10) == 1
    assert pages_for(8192, 8) == 8


def test_seq_scan_cost_formula():
    cost = seq_scan_cost(1000, 100_000, 2)
    assert cost == pytest.approx(1000 * 1.0 + 100_000 * 0.01 + 100_000 * 2 * 0.0025)


def test_index_height_grows_slowly():
    assert index_height(100) == 1
    assert index_height(500_000) == 3


def test_cardenas_limits():
    assert cardenas(1000, 1) == pytest.approx(1.0, rel=0.01)
    assert cardenas(1000, 10_000_000) == pytest.approx(1000, rel=0.001)
    assert cardenas(1000, 500) < 500            # some rows share a page


def test_index_wins_for_one_row_and_loses_for_most_rows():
    pages, rows = 5905, 500_000
    seq = seq_scan_cost(pages, rows, 1)
    assert index_scan_cost(pages, rows, 1, 1 / rows, 0) < seq / 100
    assert index_scan_cost(pages, rows, 0.33 * rows, 0.33, 0) > seq


def test_index_scan_cost_grows_with_selectivity():
    costs = [index_scan_cost(5905, 500_000, s * 500_000, s, 0) for s in (0.0001, 0.001, 0.01, 0.1)]
    assert costs == sorted(costs)


def test_hash_join_beats_nested_loop_on_big_inputs():
    hj = hash_join_cost(10_000, 100, 500_000, 6000, 1, 500_000)
    nl = block_nested_loop_cost(500_000, 6000, 10_000, 100, 1, 500_000)
    assert hj < nl / 100


def test_hash_join_spills_when_build_side_does_not_fit_memory():
    fits = hash_join_cost(1000, P.memory_pages, 100_000, 5000, 1, 1000)
    spills = hash_join_cost(1000, P.memory_pages + 1, 100_000, 5000, 1, 1000)
    assert spills > fits + 5000


def test_nested_loop_needs_extra_passes_for_big_outer():
    small_outer = block_nested_loop_cost(100, 5, 1000, 50, 1, 100)
    big_outer = block_nested_loop_cost(100_000, 5 * P.memory_pages, 1000, 50, 1, 100)
    assert big_outer > small_outer


def test_index_nested_loop_is_cheap_only_for_few_outer_rows():
    assert index_nested_loop_cost(1, 5, 0, 5) < index_nested_loop_cost(100_000, 5, 0, 500_000) / 1000


def test_sort_and_aggregate_costs_are_positive_and_grow():
    assert sort_cost(1000, 10) < sort_cost(1_000_000, 10_000)
    assert aggregate_cost(1000, 10, 1) < aggregate_cost(1_000_000, 10, 1)