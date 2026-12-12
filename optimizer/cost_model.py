"""
Feature 4 (part 2): the cost model.

Cost = a number that says how expensive an operator is. We use the same units
as PostgreSQL ("1.0 = reading one page sequentially from disk"), so our numbers
are roughly comparable with the cost shown by PostgreSQL's EXPLAIN.

    I/O  cost = pages read   x  (sequential or random) page cost
    CPU  cost = rows handled x  small per-row cost

Every function below is PURE: numbers in, one number out. The physical planner
(physical_plan.py) calls them to compare alternatives, e.g.
    sequential scan  vs  index scan
    block nested loop vs  hash join vs  index nested loop

The functions that cost a JOIN return only the join's OWN cost; the cost of
producing its two inputs is added by the planner.
"""
import math
from dataclasses import dataclass


@dataclass(frozen=True)
class CostParams:
    seq_page_cost: float = 1.0          # read one page in order
    random_page_cost: float = 4.0       # read one page from a random place
    cpu_tuple_cost: float = 0.01        # process one row
    cpu_index_tuple_cost: float = 0.005  # process one index entry
    cpu_operator_cost: float = 0.0025   # evaluate one comparison / hash
    memory_pages: int = 1024            # memory for hash tables / join buffers (8 MB)
    page_size: int = 8192               # bytes per page
    index_fanout: int = 200             # child pointers per B-tree page
    index_entries_per_leaf: int = 250   # index entries per leaf page


DEFAULT_PARAMS = CostParams()


def pages_for(rows: float, width: int, p: CostParams = DEFAULT_PARAMS) -> int:
    """Disk pages needed to hold `rows` rows of `width` bytes each."""
    return max(1, math.ceil(rows * width / p.page_size))


# --------------------------------------------------------------------------- #
# Scans
# --------------------------------------------------------------------------- #
def seq_scan_cost(table_pages: int, table_rows: float, n_filters: int,
                  p: CostParams = DEFAULT_PARAMS) -> float:
    """Read EVERY page, test every row against every filter."""
    return (table_pages * p.seq_page_cost
            + table_rows * p.cpu_tuple_cost
            + table_rows * n_filters * p.cpu_operator_cost)


def index_height(table_rows: float, p: CostParams = DEFAULT_PARAMS) -> int:
    return max(1, math.ceil(math.log(max(table_rows, 2.0), p.index_fanout)))


def cardenas(table_pages: int, fetches: float) -> float:
    """
    Expected number of DISTINCT pages touched when `fetches` rows are fetched
    at random from a table of `table_pages` pages (Cardenas' formula).
    """
    if table_pages <= 1:
        return 1.0
    return table_pages * (1.0 - math.exp(fetches * math.log1p(-1.0 / table_pages)))


def index_scan_cost(table_pages: int, table_rows: float, matching_rows: float,
                    selectivity: float, n_other_filters: int,
                    p: CostParams = DEFAULT_PARAMS) -> float:
    """
    Walk the B-tree to the first match, read the matching index entries, then
    fetch each matching row from the table. We assume the table is NOT stored in
    index order, so every matching row may sit on a different page (random I/O).
    """
    height = index_height(table_rows, p)
    leaf_pages = max(1, math.ceil(selectivity * math.ceil(table_rows / p.index_entries_per_leaf)))
    index_io = height * p.random_page_cost + (leaf_pages - 1) * p.seq_page_cost
    heap_pages = min(float(table_pages), cardenas(table_pages, matching_rows))
    heap_io = heap_pages * p.random_page_cost
    cpu = (matching_rows * (p.cpu_index_tuple_cost + p.cpu_tuple_cost)
           + matching_rows * n_other_filters * p.cpu_operator_cost)
    return index_io + heap_io + cpu


# --------------------------------------------------------------------------- #
# Joins  (own cost only; inputs are costed by the caller)
# --------------------------------------------------------------------------- #
def block_nested_loop_cost(outer_rows: float, outer_pages: int, inner_rows: float,
                           inner_pages: int, n_conditions: int, out_rows: float,
                           p: CostParams = DEFAULT_PARAMS) -> float:
    """
    Load the outer input in blocks that fit in memory; for each block, re-read
    the whole inner input and compare every pair of rows.
    """
    blocks = max(1, math.ceil(outer_pages / max(1, p.memory_pages - 2)))
    rescan = inner_pages * p.seq_page_cost + inner_rows * p.cpu_tuple_cost
    comparisons = outer_rows * inner_rows * max(1, n_conditions) * p.cpu_operator_cost
    return (blocks - 1) * rescan + comparisons + out_rows * p.cpu_tuple_cost


def hash_join_cost(build_rows: float, build_pages: int, probe_rows: float,
                   probe_pages: int, n_conditions: int, out_rows: float,
                   p: CostParams = DEFAULT_PARAMS) -> float:
    """
    Build a hash table from the build input, then look every probe row up in it.
    If the hash table does not fit in memory, both inputs are written to disk in
    partitions and read back (the classic 3 x (B(R) + B(S)) cost).
    """
    build = build_rows * (p.cpu_tuple_cost + p.cpu_operator_cost)
    probe = probe_rows * p.cpu_operator_cost * max(1, n_conditions)
    spill = 0.0 if build_pages <= p.memory_pages else 2 * (build_pages + probe_pages) * p.seq_page_cost
    return build + probe + spill + out_rows * p.cpu_tuple_cost


def index_nested_loop_cost(outer_rows: float, matches_per_lookup: float, n_inner_filters: int,
                           out_rows: float, p: CostParams = DEFAULT_PARAMS) -> float:
    """
    For every outer row, look its join value up in an index on the inner table.
    Upper index levels are assumed cached, so a lookup = 1 random page (leaf) plus
    one random page per matching row.
    """
    per_lookup = (p.random_page_cost * (1 + matches_per_lookup)
                  + matches_per_lookup * (p.cpu_index_tuple_cost + p.cpu_tuple_cost
                                          + n_inner_filters * p.cpu_operator_cost))
    return outer_rows * per_lookup + out_rows * p.cpu_tuple_cost


# --------------------------------------------------------------------------- #
# Operators above the joins
# --------------------------------------------------------------------------- #
def sort_cost(rows: float, pages: int, p: CostParams = DEFAULT_PARAMS) -> float:
    cpu = 2.0 * rows * math.log2(max(rows, 2.0)) * p.cpu_operator_cost
    spill = 0.0 if pages <= p.memory_pages else 2 * pages * p.seq_page_cost
    return cpu + spill


def aggregate_cost(rows: float, groups: float, n_aggregates: int,
                   p: CostParams = DEFAULT_PARAMS) -> float:
    return rows * p.cpu_operator_cost * (n_aggregates + 1) + groups * p.cpu_tuple_cost