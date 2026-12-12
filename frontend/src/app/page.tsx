"use client";

import { useState } from "react";
import OptimizeResultView from "@/components/OptimizeResultView";
import QueryBox from "@/components/QueryBox";
import { optimize } from "@/lib/api";
import type { OptimizeResult } from "@/lib/types";

const START = `SELECT c.name, SUM(oi.quantity * oi.unit_price) AS revenue
FROM order_items oi, customers c, orders o, products p
WHERE c.id = o.customer_id AND o.id = oi.order_id AND oi.product_id = p.id
  AND c.city = 'Karachi' AND p.category = 'Books' AND o.order_date >= DATE '2024-01-01'
GROUP BY c.name
ORDER BY revenue DESC
LIMIT 10`;

export default function OptimizerPage() {
  const [sql, setSql] = useState(START);
  const [maxDp, setMaxDp] = useState(8);
  const [analyze, setAnalyze] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<OptimizeResult | null>(null);

  async function run() {
    setBusy(true);
    setError(null);
    try {
      setResult(await optimize(sql, maxDp, analyze));
    } catch (e) {
      setResult(null);
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <div className="hero"><span className="eyebrow">Cost-based SQL optimizer</span><h1>Query optimizer</h1></div>
      <p className="sub">Write a SELECT query. The optimizer rewrites it, searches the cheapest join order and shows the plan with estimated costs.</p>

      <div className="card">
        <QueryBox sql={sql} onChange={setSql} />
        <div className="row">
          <label className="opt">Dynamic programming up to
            <input type="number" min={2} max={12} value={maxDp} onChange={(e) => setMaxDp(Number(e.target.value) || 8)} /> tables
          </label>
          <label className="opt"><input type="checkbox" checked={analyze} onChange={(e) => setAnalyze(e.target.checked)} />
            count real rows (needs PostgreSQL, a bit slower)
          </label>
          <span className="spacer" style={{ flex: 1 }} />
          <button className="primary" disabled={busy || !sql.trim()} onClick={run}>{busy ? "Optimizing..." : "Optimize"}</button>
        </div>
        {error && <div className="error">{error}</div>}
      </div>

      {result && <OptimizeResultView r={result} />}
    </div>
  );
}