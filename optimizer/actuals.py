"""
Count the REAL number of rows each plan node produces, so that we can compare
them with our estimates ("estimated vs actual"). Uses plain COUNT(*) queries
against PostgreSQL; used only by cost_cli.py --analyze.
"""
from typing import Dict, List, Optional

from .logical_plan import (Aggregate, Join, Limit, Plan, Project, Prune, Scan, Sort,
                           all_predicates)
from .physical_plan import PhysNode


def _scans(plan: Plan) -> List[Scan]:
    found = [plan] if isinstance(plan, Scan) else []
    for c in plan.children:
        found += _scans(c)
    return found


def _from_where(plan: Plan) -> str:
    tables = ", ".join(f"{s.table} AS {s.alias}" for s in _scans(plan))
    conditions = " AND ".join(str(p) for p in all_predicates(plan))
    return f"FROM {tables}" + (f" WHERE {conditions}" if conditions else "")


class ActualCounter:
    def __init__(self, dsn: str, timeout_seconds: int = 120):
        import psycopg2
        self.conn = psycopg2.connect(dsn)
        self.conn.autocommit = True
        with self.conn.cursor() as cur:
            cur.execute(f"SET statement_timeout = {int(timeout_seconds) * 1000}")
        self._cache: Dict[int, Optional[float]] = {}

    def close(self) -> None:
        self.conn.close()

    def rows(self, plan: Plan) -> Optional[float]:
        key = id(plan)
        if key not in self._cache:
            try:
                self._cache[key] = self._rows(plan)
            except Exception:                      # timeout or SQL problem: no actual value
                self._cache[key] = None
        return self._cache[key]

    def _count(self, sql: str) -> float:
        with self.conn.cursor() as cur:
            cur.execute(sql)
            return float(cur.fetchone()[0])

    def _rows(self, plan: Plan) -> Optional[float]:
        if isinstance(plan, Limit):
            child = self.rows(plan.child)
            return None if child is None else min(float(plan.count), child)
        if isinstance(plan, (Sort, Project, Prune)):
            return self.rows(plan.child)
        if isinstance(plan, Aggregate):
            if not plan.group_by:
                return 1.0
            cols = ", ".join(str(c) for c in plan.group_by)
            return self._count(f"SELECT COUNT(*) FROM (SELECT 1 {_from_where(plan.child)} GROUP BY {cols}) g")
        if isinstance(plan, Join) and not plan.predicates:        # cross product: multiply, do not run it
            left, right = self.rows(plan.left), self.rows(plan.right)
            return None if left is None or right is None else left * right
        return self._count(f"SELECT COUNT(*) {_from_where(plan)}")


def annotate_actuals(root: PhysNode, counter: ActualCounter) -> None:
    for node in root.walk():
        if node.logical is not None:
            node.actual_rows = counter.rows(node.logical)