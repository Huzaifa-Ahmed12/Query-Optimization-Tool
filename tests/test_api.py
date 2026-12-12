"""Tests of the FastAPI backend (they use stats.json from the project folder; the benchmark test needs PostgreSQL)."""
import os
import time

import pytest
from fastapi.testclient import TestClient

from backend.app import config
from backend.app.examples import EXAMPLES
from backend.app.main import app

pytestmark = pytest.mark.skipif(not config.STATS_PATH.exists(), reason="stats.json not found (run collect_stats)")
client = TestClient(app)


def test_health_reports_statistics():
    data = client.get("/api/health").json()
    assert data["status"] == "ok" and data["statistics_loaded"] is True
    assert "connected" in data["database"]


def test_schema_lists_the_four_tables_with_statistics():
    tables = {t["name"]: t for t in client.get("/api/schema").json()["tables"]}
    assert {"customers", "orders", "order_items", "products"} <= set(tables)
    assert tables["customers"]["row_count"] > 0
    assert any(c["name"] == "city" and c["distinct"] for c in tables["customers"]["columns"])


@pytest.mark.parametrize("example", EXAMPLES, ids=[e["id"] for e in EXAMPLES])
def test_every_example_query_optimizes(example):
    r = client.post("/api/optimize", json={"sql": example["sql"]})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["costs"]["optimized"] <= d["costs"]["as_written"] <= d["costs"]["naive"]
    assert d["plans"]["optimized"]["Node Type"]
    assert len(d["rewrite_steps"]) == 3


def test_bad_join_order_is_repaired():
    d = client.post("/api/optimize", json={"sql": EXAMPLES[0]["sql"]}).json()
    assert d["join_order"]["reordered"] is True
    assert d["costs"]["as_written_vs_optimized"] > 100
    assert d["search"][0]["method"] == "dynamic programming"
    assert d["left_deep_orders"] and d["left_deep_orders"][0]["cost"] <= d["left_deep_orders"][-1]["cost"]


def test_good_join_order_is_kept():
    d = client.post("/api/optimize", json={"sql": EXAMPLES[1]["sql"]}).json()
    assert d["join_order"]["reordered"] is False


def test_bad_sql_gives_a_readable_422():
    r = client.post("/api/optimize", json={"sql": "SELECT x FROM nope"})
    assert r.status_code == 422 and r.json()["error"] == "SQLValidationError"
    r = client.post("/api/optimize", json={"sql": "DROP TABLE orders"})
    assert r.status_code == 422 and r.json()["error"] == "UnsupportedSQLError"


def test_request_validation():
    assert client.post("/api/optimize", json={"sql": ""}).status_code == 422
    assert client.post("/api/optimize", json={"sql": "SELECT 1", "max_dp": 99}).status_code == 422
    assert client.post("/api/benchmark", json={"sql": "SELECT 1", "repeats": 0}).status_code == 422


def test_unknown_benchmark_id_is_404():
    assert client.get("/api/benchmark/doesnotexist").status_code == 404


@pytest.mark.skipif(not os.environ.get("OPT_TEST_DSN"), reason="set OPT_TEST_DSN (and OPT_DSN) to test the benchmark")
def test_benchmark_job_runs_and_reports():
    sql = ("SELECT c.city, COUNT(*) AS n FROM customers c, orders o "
           "WHERE c.id = o.customer_id AND o.order_date >= DATE '2024-12-01' GROUP BY c.city")
    r = client.post("/api/benchmark", json={"sql": sql, "repeats": 1, "naive_timeout": 1})
    assert r.status_code == 202
    job_id = r.json()["id"]
    for _ in range(120):
        job = client.get(f"/api/benchmark/{job_id}").json()
        if job["status"] != "running":
            break
        time.sleep(1)
    assert job["status"] == "done", job
    versions = {v["key"]: v for v in job["result"]["versions"]}
    assert versions["naive"]["timed_out"] and versions["optimized"]["finished"]
    assert job["result"]["same_rows"] is True