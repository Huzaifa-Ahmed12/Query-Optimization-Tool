"use client";

import { useState } from "react";
import { cost, ratio } from "@/lib/format";
import type { OptimizeResult } from "@/lib/types";
import LogicalTree from "./LogicalTree";
import PlanTree from "./PlanTree";
import Tabs from "./Tabs";

type Tab = "plan" | "rewrite" | "join" | "explain";
type Which = "optimized" | "as_written" | "naive";

function Stat({ label, value, hint, cls }: { label: string; value: string; hint: string; cls?: string }) {
  return (
    <div className={`card stat ${cls ?? ""}`} style={{ marginBottom: 0 }}>
      <div className="label">{label}</div>
      <div className="value">{value}</div>
      <div className="hint">{hint}</div>
    </div>
  );
}

export default function OptimizeResultView({ r }: { r: OptimizeResult }) {
  const [tab, setTab] = useState<Tab>("plan");
  const [which, setWhich] = useState<Which>("optimized");
  const [verbose, setVerbose] = useState(false);
  const speedup = r.costs.naive_vs_optimized;
  const fixedGain = r.costs.as_written_vs_optimized;

  return (
    <div>
      {r.warnings.map((w, i) => <div key={i} className="warn">{w}</div>)}
      {r.analyze_error && <div className="warn">Real row counts could not be collected: {r.analyze_error}</div>}

      <div className="grid cols3" style={{ marginBottom: 16 }}>
        <Stat label="Naive plan (no optimization)" value={cost(r.costs.naive)} hint="cross joins first, filter last" cls="worst" />
        <Stat label="Rewritten, join order as written" value={cost(r.costs.as_written)} hint="filters pushed down, joins in your FROM order" />
        <Stat label="Optimized plan" value={cost(r.costs.optimized)} hint={`planned in ${r.planning_ms.toFixed(1)} ms`} cls="best" />
      </div>

      <div className="card">
        <div className="row" style={{ margin: 0, gap: 24 }}>
          <div>
            <div className="muted" style={{ fontSize: 13 }}>Estimated improvement over the naive plan</div>
            <div className="big">{ratio(speedup)}</div>
          </div>
          <div>
            <div className="muted" style={{ fontSize: 13 }}>from join ordering alone</div>
            <div className="big" style={{ color: r.join_order.reordered ? "var(--accent)" : "var(--muted)" }}>{ratio(fixedGain)}</div>
          </div>
        </div>
        {r.join_order.chosen && (
          <div style={{ marginTop: 12 }}>
            <div className="mono"><span className="muted">as written : </span>{r.join_order.as_written}</div>
            <div className="mono"><span className="muted">chosen     : </span>{r.join_order.chosen}
              {r.join_order.reordered ? <span className="badge good" style={{ marginLeft: 8 }}>reordered</span>
                : <span className="badge" style={{ marginLeft: 8 }}>already good</span>}
            </div>
          </div>
        )}
      </div>

      <Tabs<Tab> active={tab} onChange={setTab} tabs={[
        { id: "plan", label: "Plan tree" },
        { id: "rewrite", label: "Rewrite steps" },
        { id: "join", label: "Join order search" },
        { id: "explain", label: "EXPLAIN text" },
      ]} />

      {tab === "plan" && (
        <div className="card">
          <div className="row" style={{ marginTop: 0 }}>
            {(["optimized", "as_written", "naive"] as Which[]).map((w) => (
              <button key={w} className={`chip ${which === w ? "on" : ""}`} onClick={() => setWhich(w)}>
                {w === "optimized" ? "Optimized" : w === "as_written" ? "Join order as written" : "Naive"}
              </button>
            ))}
            <span className="muted" style={{ fontSize: 13 }}>
              Click a node to fold it. The thin bar shows the node&apos;s own share of the total cost.
              {r.analyzed && which === "optimized" ? " Badges compare estimated and real rows." : ""}
            </span>
          </div>
          <PlanTree plan={r.plans[which]} />
        </div>
      )}

      {tab === "rewrite" && (
        <div>
          {r.rewrite_steps.map((s, i) => (
            <div className="card" key={i}>
              <h2>{i + 1}. {s.rule} {s.changed ? <span className="badge good">changed the plan</span> : <span className="badge">no change</span>}</h2>
              <p className="muted">{s.description}</p>
              <div className="grid cols2">
                <div><h3>Before</h3><div className="sqlbox"><LogicalTree tree={s.before_tree} /></div></div>
                <div><h3>After</h3><div className="sqlbox"><LogicalTree tree={s.after_tree} /></div></div>
              </div>
            </div>
          ))}
        </div>
      )}

      {tab === "join" && (
        <div>
          {r.search.map((s, i) => (
            <div className="card" key={i}>
              <h2>{s.method === "dynamic programming" ? "Dynamic programming" : "Greedy search"} over {s.tables} inputs</h2>
              <p className="muted">
                {s.groups_solved} table groups solved, {s.joins_costed} joins costed in {s.ms} ms.
              </p>
              {s.top_splits.length > 0 && (
                <table>
                  <thead><tr><th>Cheapest ways to build the final result</th><th className="num">Cost</th></tr></thead>
                  <tbody>{s.top_splits.map((t, j) => (
                    <tr key={j} className={j === 0 ? "best" : ""}><td className="mono">{t.text}</td><td className="num">{cost(t.cost)}</td></tr>
                  ))}</tbody>
                </table>
              )}
            </div>
          ))}
          {r.left_deep_orders.length > 0 && (
            <div className="card">
              <h2>Left-deep join orders without cross products</h2>
              <p className="muted">Every order in which one table is added at a time, cheapest first.</p>
              <table>
                <thead><tr><th>Order</th><th className="num">Cost</th><th className="num">vs best</th></tr></thead>
                <tbody>{r.left_deep_orders.map((o, i) => (
                  <tr key={i} className={i === 0 ? "best" : ""}>
                    <td className="mono">{o.order}</td><td className="num">{cost(o.cost)}</td>
                    <td className="num">{ratio(o.cost / r.left_deep_orders[0].cost)}</td>
                  </tr>
                ))}</tbody>
              </table>
            </div>
          )}
          {r.search.length === 0 && <div className="card muted">A single table: there is no join order to search.</div>}
        </div>
      )}

      {tab === "explain" && (
        <div className="grid cols2">
          <div className="card">
            <div className="row" style={{ marginTop: 0 }}>
              <h2 style={{ margin: 0 }}>Optimized plan</h2>
              <label className="opt"><input type="checkbox" checked={verbose} onChange={(e) => setVerbose(e.target.checked)} /> show columns (verbose)</label>
            </div>
            <pre>{verbose ? r.explain_text_verbose : r.explain_text}</pre>
          </div>
          <div className="card">
            <h2>Before optimization</h2>
            <pre>{r.naive_explain_text}</pre>
          </div>
        </div>
      )}
    </div>
  );
}