"""
Feature 7: benchmark - run the plans on a real PostgreSQL and measure the time.

Four versions of the same query are executed:

    naive        cross joins in FROM order, ONE filter on top (our naive plan)
    as_written   rewrite rules applied, join order exactly as written in the query
    optimized    rewrite rules + the join order chosen by the optimizer (Features 3 + 5)
    postgresql   the original query, optimized by PostgreSQL's own planner (the reference)

The first three are run with  join_collapse_limit = 1  so that PostgreSQL keeps the join
order we give it (it still picks the join algorithms itself). Every run has a time limit
(statement_timeout): a plan that does not finish is reported as "timed out", which is a
legitimate result - it means "at least this slow".

Fairness rules:
    * each version runs in its own connection with its own settings
    * one untimed warm-up run fills the caches, then `repeats` timed runs are made
    * parallel query is switched off by default (so the comparison is about plans, not cores)
    * all versions that finish must return the same rows (checked with a digest)
"""
import hashlib
import json
import math
import re
import time
from dataclasses import dataclass, field
from decimal import Decimal
from statistics import median
from typing import Dict, List, Optional, Sequence, Tuple

from .ast_nodes import Query
from .catalog import Catalog
from .join_order import JOIN_OPS, MAX_DP_TABLES, JoinOrderPlanner, find_join_block
from .logical_plan import build_logical_plan
from .physical_plan import PhysicalPlanner, fmt_cost
from .rewrite_rules import rewrite
from .sqlgen import naive_sql, ordered_sql

KEEP_ORDER = {"join_collapse_limit": 1, "from_collapse_limit": 1}


@dataclass
class Variant:
    key: str
    title: str
    sql: str
    settings: Dict[str, int]
    est_cost: Optional[float]          # cost estimated by OUR optimizer (None for PostgreSQL's own plan)
    timeout: float                     # seconds


@dataclass
class Outcome:
    variant: Variant
    times: List[float] = field(default_factory=list)       # seconds of the timed runs
    timed_out: bool = False
    error: Optional[str] = None
    rows: Optional[int] = None
    digest: Optional[str] = None
    pg_cost: Optional[float] = None                        # PostgreSQL's own estimate for this SQL

    @property
    def finished(self) -> bool:
        return bool(self.times) and not self.timed_out and self.error is None

    @property
    def typical(self) -> Optional[float]:
        return median(self.times) if self.times else None


# --------------------------------------------------------------------------- #
# Building the versions
# --------------------------------------------------------------------------- #
def build_variants(query: Query, catalog: Catalog, timeout: float = 60.0, naive_timeout: float = 15.0,
                   include_naive: bool = True, max_dp_tables: int = MAX_DP_TABLES) -> List[Variant]:
    naive_logical = build_logical_plan(query)
    rewritten, _ = rewrite(naive_logical, catalog)
    naive_cost = PhysicalPlanner(catalog).plan(naive_logical).cost
    written = PhysicalPlanner(catalog).plan(rewritten)
    best = JoinOrderPlanner(catalog, max_dp_tables=max_dp_tables).plan(rewritten)

    top = next((n for n in best.walk() if n.op in JOIN_OPS), None)
    variants: List[Variant] = []
    if include_naive:
        variants.append(Variant("naive", "naive: cross joins, one filter on top", naive_sql(query),
                                dict(KEEP_ORDER), naive_cost, naive_timeout))
    variants.append(Variant("as_written", "rewritten, join order as written",
                            ordered_sql(query, find_join_block(rewritten)),
                            dict(KEEP_ORDER), written.cost, timeout))
    variants.append(Variant("optimized", "rewritten + optimized join order",
                            ordered_sql(query, top.logical if top is not None else None),
                            dict(KEEP_ORDER), best.cost, timeout))
    variants.append(Variant("postgresql", "PostgreSQL's own optimizer", query.sql.strip().rstrip(";"),
                            {}, None, timeout))
    return variants


# --------------------------------------------------------------------------- #
# Running
# --------------------------------------------------------------------------- #
def _norm(value) -> str:
    if isinstance(value, Decimal):
        return str(value.quantize(Decimal("0.0001")))
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value)


def digest_rows(rows: Sequence[tuple]) -> Tuple[int, str]:
    """(row count, short hash). The order of the rows does not matter."""
    lines = sorted("|".join(_norm(v) for v in row) for row in rows)
    return len(rows), hashlib.md5("\n".join(lines).encode()).hexdigest()[:12]


def _pg_cost(cur, sql: str) -> Optional[float]:
    try:
        cur.execute("EXPLAIN " + sql)
        m = re.search(r"cost=[\d.]+\.\.([\d.]+)", cur.fetchone()[0])
        return float(m.group(1)) if m else None
    except Exception:
        return None


def run_variant(dsn: str, variant: Variant, repeats: int = 3, warmup: bool = True,
                parallel: bool = False) -> Outcome:
    import psycopg2
    from psycopg2 import errors

    out = Outcome(variant)
    conn = psycopg2.connect(dsn)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(f"SET statement_timeout = {int(variant.timeout * 1000)}")
            if not parallel:
                cur.execute("SET max_parallel_workers_per_gather = 0")
            for name, value in variant.settings.items():
                cur.execute(f"SET {name} = {int(value)}")
            out.pg_cost = _pg_cost(cur, variant.sql)

            total_runs = repeats + (1 if warmup else 0)
            for i in range(total_runs):
                started = time.perf_counter()
                try:
                    cur.execute(variant.sql)
                    rows = cur.fetchall()
                except errors.QueryCanceled:
                    out.timed_out = True
                    break
                elapsed = time.perf_counter() - started
                if i == 0:
                    out.rows, out.digest = digest_rows(rows)
                if not (warmup and i == 0):
                    out.times.append(elapsed)
    except Exception as e:                                   # e.g. a SQL problem: report it, do not crash
        out.error = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
    finally:
        conn.close()
    return out


def run_benchmark(dsn: str, variants: Sequence[Variant], repeats: int = 3, warmup: bool = True,
                  parallel: bool = False, progress=None) -> List[Outcome]:
    outcomes = []
    for v in variants:
        if progress:
            progress(v)
        outcomes.append(run_variant(dsn, v, repeats, warmup, parallel))
    return outcomes


# --------------------------------------------------------------------------- #
# Reporting
# --------------------------------------------------------------------------- #
def _time_text(o: Outcome) -> str:
    if o.error:
        return "ERROR"
    if o.timed_out:
        return f"> {o.variant.timeout:g} s (timed out)"
    return f"{o.typical:.3f} s"


def _lower_bound(o: Outcome) -> Optional[float]:
    """Seconds the version needed: exact if it finished, a lower bound if it timed out."""
    if o.finished:
        return o.typical
    if o.timed_out:
        return o.variant.timeout
    return None


def _versus(o: Outcome, base: Optional[Outcome]) -> str:
    if base is None or not base.finished:
        return ""
    if o is base:
        return "1.0x (reference)"
    t = _lower_bound(o)
    if t is None:
        return ""
    ratio = t / base.typical if base.typical else float("inf")
    if o.timed_out:
        return f"at least {ratio:,.0f}x slower"
    return f"{ratio:,.1f}x slower" if ratio >= 1.05 else f"{ratio:,.2f}x (about the same)" if ratio > 0.95 else f"{1 / ratio:,.1f}x faster"


def _bars(outcomes: Sequence[Outcome], width: int = 36) -> List[str]:
    values = [_lower_bound(o) for o in outcomes]
    known = [v for v in values if v]
    if not known:
        return ["" for _ in outcomes]
    floor = min(known) / 10.0                    # the fastest bar is never empty, equal times give equal bars
    span = math.log10(max(known) / floor)
    bars = []
    for o, v in zip(outcomes, values):
        if not v:
            bars.append("")
            continue
        n = max(1, round(width * math.log10(v / floor) / span))
        bars.append("#" * n + (">" if o.timed_out else ""))
    return bars


def format_report(outcomes: Sequence[Outcome], repeats: int, parallel: bool, server: str = "") -> str:
    base = next((o for o in outcomes if o.variant.key == "optimized"), None)
    lines = [f"BENCHMARK RESULTS  ({server + ', ' if server else ''}median of {repeats} timed runs after 1 warm-up, "
             f"parallel query {'on' if parallel else 'off'}; times are log-scaled in the bars)",
             "=" * 100,
             f"{'version':<40} {'our cost':>11} {'PG cost':>11} {'time':>22}   vs optimized"]
    lines.append("-" * 100)
    bars = _bars(outcomes)
    for o, bar in zip(outcomes, bars):
        est = fmt_cost(o.variant.est_cost) if o.variant.est_cost is not None else "-"
        pg = fmt_cost(o.pg_cost) if o.pg_cost is not None else "-"
        lines.append(f"{o.variant.title:<40} {est:>11} {pg:>11} {_time_text(o):>22}   {_versus(o, base)}")
        if bar:
            lines.append(f"    {bar}")
        if o.error:
            lines.append(f"    error: {o.error}")
    lines.append("-" * 100)

    finished = [o for o in outcomes if o.finished]
    digests = {o.digest for o in finished}
    if len(finished) >= 2:
        if len(digests) == 1:
            lines.append(f"Result check: all {len(finished)} finished versions returned the same "
                         f"{finished[0].rows} rows (digest {finished[0].digest}).")
        else:
            lines.append("Result check: WARNING - the versions returned different rows: " +
                         ", ".join(f"{o.variant.key}={o.digest}" for o in finished) +
                         "  (ORDER BY ... LIMIT with ties can cause this legitimately)")
    lines.append("A timed-out version did not finish: its real time is at least the limit shown.")
    return "\n".join(lines)


def markdown_table(outcomes: Sequence[Outcome]) -> str:
    base = next((o for o in outcomes if o.variant.key == "optimized"), None)
    rows = ["| Version | Our estimated cost | PostgreSQL's estimate | Time | Compared with optimized |",
            "|---|---|---|---|---|"]
    for o in outcomes:
        est = fmt_cost(o.variant.est_cost) if o.variant.est_cost is not None else "-"
        pg = fmt_cost(o.pg_cost) if o.pg_cost is not None else "-"
        rows.append(f"| {o.variant.title} | {est} | {pg} | {_time_text(o)} | {_versus(o, base)} |")
    return "\n".join(rows)


def to_json(outcomes: Sequence[Outcome], query_sql: str, repeats: int, parallel: bool, server: str) -> str:
    return json.dumps({
        "query": query_sql, "server": server, "repeats": repeats, "parallel": parallel,
        "versions": [{
            "key": o.variant.key, "title": o.variant.title, "sql": o.variant.sql,
            "settings": o.variant.settings, "timeout_seconds": o.variant.timeout,
            "our_estimated_cost": o.variant.est_cost, "postgres_estimated_cost": o.pg_cost,
            "times_seconds": o.times, "median_seconds": o.typical, "timed_out": o.timed_out,
            "error": o.error, "rows": o.rows, "digest": o.digest,
        } for o in outcomes]}, indent=2)