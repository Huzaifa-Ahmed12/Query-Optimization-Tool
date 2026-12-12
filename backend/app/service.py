"""
The glue between the web API and the optimizer packages (Features 1-7).
No optimizer logic lives here: every function calls the existing modules and turns the results into
plain dictionaries that can be sent as JSON.
"""
import json
import threading
import time
import uuid
from dataclasses import asdict
from typing import Any, Dict, List, Optional

from optimizer.actuals import ActualCounter, annotate_actuals
from optimizer.benchmark import (_versus, build_variants, digest_rows, run_variant)
from optimizer.catalog import Catalog
from optimizer.explain import build_explain, explain, render_json
from optimizer.join_order import (JOIN_OPS, JoinOrderPlanner, find_join_block, logical_order_text, order_text)
from optimizer.logical_plan import Plan, build_logical_plan
from optimizer.parser import SQLValidationError, UnsupportedSQLError, parse_sql
from optimizer.physical_plan import PhysicalPlanner
from optimizer.rewrite_rules import rewrite

from . import config


class ApiError(Exception):
    """An error the user can fix (bad SQL, missing statistics ...). Becomes an HTTP 4xx/5xx answer."""

    def __init__(self, status: int, kind: str, message: str):
        super().__init__(message)
        self.status, self.kind, self.message = status, kind, message


# --------------------------------------------------------------------------- #
# Catalog (schema + statistics), loaded once from stats.json
# --------------------------------------------------------------------------- #
_catalog: Optional[Catalog] = None
_lock = threading.Lock()


def get_catalog(reload: bool = False) -> Catalog:
    global _catalog
    with _lock:
        if _catalog is None or reload:
            if not config.STATS_PATH.exists():
                raise ApiError(503, "StatsMissing",
                               f"{config.STATS_PATH.name} not found. Run: python -m optimizer.collect_stats "
                               f"--dsn \"...\" --out stats.json")
            _catalog = Catalog.load(str(config.STATS_PATH))
        return _catalog


def database_status() -> Dict[str, Any]:
    """Can we reach PostgreSQL? (the optimizer itself only needs stats.json, the benchmark needs the database)"""
    try:
        import psycopg2
        conn = psycopg2.connect(config.DSN + " connect_timeout=3")
        try:
            with conn.cursor() as cur:
                cur.execute("SHOW server_version")
                return {"connected": True, "server": "PostgreSQL " + cur.fetchone()[0].split()[0], "error": None}
        finally:
            conn.close()
    except Exception as e:
        text = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
        return {"connected": False, "server": None, "error": text}


def health() -> Dict[str, Any]:
    stats_ok = config.STATS_PATH.exists()
    return {"status": "ok", "statistics_loaded": stats_ok, "statistics_file": config.STATS_PATH.name,
            "database": database_status()}


def schema() -> Dict[str, Any]:
    cat = get_catalog()
    tables = []
    for name in cat.table_names():
        ts = cat.table_stats(name) if cat.has_stats else None
        tables.append({
            "name": name,
            "row_count": ts.row_count if ts else None,
            "page_count": ts.page_count if ts else None,
            "columns": [{
                "name": col,
                "type": ts.columns[col].data_type if ts and col in ts.columns else None,
                "distinct": ts.columns[col].n_distinct if ts and col in ts.columns else None,
                "nulls": ts.columns[col].null_count if ts and col in ts.columns else None,
                "min": ts.columns[col].min_value if ts and col in ts.columns else None,
                "max": ts.columns[col].max_value if ts and col in ts.columns else None,
            } for col in cat.columns(name)],
            "indexes": [{"name": ix.name, "columns": ix.columns, "unique": ix.unique, "primary": ix.primary}
                        for ix in cat.indexes_for(name)],
        })
    return {"tables": tables}


# --------------------------------------------------------------------------- #
# Optimize
# --------------------------------------------------------------------------- #
def _logical_tree(plan: Plan) -> Dict[str, Any]:
    return {"label": plan.label(), "children": [_logical_tree(c) for c in plan.children]}


def _physical_tree(phys, verbose: bool = False) -> Dict[str, Any]:
    return json.loads(render_json(build_explain(phys, verbose)))[0]["Plan"]


def _parse(sql: str, cat: Catalog):
    try:
        return parse_sql(sql, cat)
    except (SQLValidationError, UnsupportedSQLError) as e:
        raise ApiError(422, type(e).__name__, str(e))


def optimize(sql: str, max_dp: int = 8, analyze: bool = False) -> Dict[str, Any]:
    cat = get_catalog()
    query = _parse(sql, cat)

    started = time.perf_counter()
    naive_logical = build_logical_plan(query)
    rewritten, steps = rewrite(naive_logical, cat)
    naive = PhysicalPlanner(cat).plan(naive_logical)
    fixed = PhysicalPlanner(cat).plan(rewritten)
    planner = JoinOrderPlanner(cat, max_dp_tables=max_dp)
    best = planner.plan(rewritten)
    planning_ms = (time.perf_counter() - started) * 1000

    actuals_error = None
    if analyze:
        try:
            counter = ActualCounter(config.DSN)
            try:
                annotate_actuals(best, counter)
            finally:
                counter.close()
        except Exception as e:
            actuals_error = (str(e).strip().splitlines() or [type(e).__name__])[0]

    block = find_join_block(rewritten)
    top_join = next((n for n in best.walk() if n.op in JOIN_OPS), None)
    orders = [{"order": text, "cost": cost} for text, cost in planner.left_deep_costs(rewritten)[:25]]

    def ratio(a: float, b: float) -> Optional[float]:
        return a / b if b > 0 else None

    return {
        "sql": query.sql,
        "warnings": list(query.warnings),
        "tables": [{"name": t.name, "alias": t.alias} for t in query.tables],
        "planning_ms": round(planning_ms, 3),
        "costs": {
            "naive": naive.cost, "as_written": fixed.cost, "optimized": best.cost,
            "naive_vs_optimized": ratio(naive.cost, best.cost),
            "as_written_vs_optimized": ratio(fixed.cost, best.cost),
        },
        "join_order": {
            "as_written": logical_order_text(block) if block is not None else None,
            "chosen": order_text(top_join) if top_join is not None else None,
            "reordered": bool(block is not None and fixed.cost > best.cost * 1.001),   # a cheaper order was found
        },
        "search": [{"method": s.method, "tables": s.tables, "groups_solved": s.groups_solved,
                    "joins_costed": s.joins_costed, "ms": round(s.seconds * 1000, 2),
                    "top_splits": [{"text": t, "cost": c} for t, c in s.top_splits]} for s in planner.searches],
        "left_deep_orders": orders,
        "rewrite_steps": [{
            "rule": s.rule, "description": s.description, "changed": s.changed,
            "before": s.before.pretty(), "after": s.after.pretty(),
            "before_tree": _logical_tree(s.before), "after_tree": _logical_tree(s.after),
        } for s in steps],
        "logical": {"naive": naive_logical.pretty(), "rewritten": rewritten.pretty(),
                    "naive_tree": _logical_tree(naive_logical), "rewritten_tree": _logical_tree(rewritten)},
        "plans": {
            "naive": _physical_tree(naive), "as_written": _physical_tree(fixed), "optimized": _physical_tree(best),
        },
        "explain_text": explain(best, "text", False),
        "explain_text_verbose": explain(best, "text", True),
        "naive_explain_text": explain(naive, "text", False),
        "analyzed": bool(analyze and actuals_error is None),
        "analyze_error": actuals_error,
    }


# --------------------------------------------------------------------------- #
# Benchmark (runs in a background thread because it can take a minute or more)
# --------------------------------------------------------------------------- #
_jobs: Dict[str, Dict[str, Any]] = {}
_jobs_lock = threading.Lock()


def _outcome_dict(o, base) -> Dict[str, Any]:
    return {
        "key": o.variant.key, "title": o.variant.title, "sql": o.variant.sql, "settings": o.variant.settings,
        "timeout": o.variant.timeout, "our_cost": o.variant.est_cost, "pg_cost": o.pg_cost,
        "times": o.times, "median": o.typical, "timed_out": o.timed_out, "error": o.error,
        "rows": o.rows, "digest": o.digest, "finished": o.finished,
        "seconds_for_ranking": o.typical if o.finished else (o.variant.timeout if o.timed_out else None),
        "versus_optimized": _versus(o, base),
    }


def _run_job(job_id: str, req, query, variants) -> None:
    job = _jobs[job_id]
    outcomes = []
    try:
        for v in variants:
            job["current"] = v.key
            job["steps"][v.key] = "running"
            out = run_variant(config.DSN, v, req.repeats, True, req.parallel)
            outcomes.append(out)
            job["steps"][v.key] = "timed_out" if out.timed_out else "error" if out.error else "done"
        base = next((o for o in outcomes if o.variant.key == "optimized"), None)
        finished = [o for o in outcomes if o.finished]
        digests = {o.digest for o in finished}
        job["result"] = {
            "server": database_status().get("server"),
            "repeats": req.repeats, "parallel": req.parallel,
            "versions": [_outcome_dict(o, base) for o in outcomes],
            "same_rows": len(finished) < 2 or len(digests) == 1,
            "compared": len(finished),
            "rows": finished[0].rows if finished else None,
        }
        job["status"] = "done"
    except Exception as e:                                          # never leave a job "running" forever
        job["status"] = "error"
        job["error"] = (str(e).strip().splitlines() or [type(e).__name__])[0]
    finally:
        job["current"] = None
        job["finished_at"] = time.time()


def start_benchmark(req) -> Dict[str, Any]:
    cat = get_catalog()
    query = _parse(req.sql, cat)
    status = database_status()
    if not status["connected"]:
        raise ApiError(503, "DatabaseUnavailable", "Cannot reach PostgreSQL: " + str(status["error"]) +
                       "  (is the server running, and is PGPASSWORD set in the terminal that started the API?)")
    with _jobs_lock:
        if any(j["status"] == "running" for j in _jobs.values()):
            raise ApiError(409, "BenchmarkBusy", "Another benchmark is still running. Wait until it has finished.")
        variants = build_variants(query, cat, req.timeout, req.naive_timeout, req.include_naive, req.max_dp)
        job_id = uuid.uuid4().hex[:10]
        _jobs[job_id] = {
            "id": job_id, "status": "running", "current": None, "started_at": time.time(), "finished_at": None,
            "steps": {v.key: "waiting" for v in variants},
            "versions": [{"key": v.key, "title": v.title, "timeout": v.timeout, "our_cost": v.est_cost,
                          "sql": v.sql, "settings": v.settings} for v in variants],
            "result": None, "error": None,
        }
        threading.Thread(target=_run_job, args=(job_id, req, query, variants), daemon=True).start()
    return get_job(job_id)


def get_job(job_id: str) -> Dict[str, Any]:
    job = _jobs.get(job_id)
    if job is None:
        raise ApiError(404, "NotFound", "Unknown benchmark id")
    end = job["finished_at"] or time.time()
    return {**job, "elapsed": round(end - job["started_at"], 1)}