"use client";

import { useState } from "react";
import { cost, rows } from "@/lib/format";
import type { PlanNode } from "@/lib/types";

const SKIP = new Set(["Node Type", "Relation Name", "Alias", "Index Name", "Startup Cost", "Total Cost",
  "Plan Rows", "Plan Width", "Actual Rows", "Plans"]);

function estimateBadge(est: number, actual: number | undefined) {
  if (actual === undefined) return null;
  const a = Math.max(actual, 1), e = Math.max(est, 1);
  const off = Math.max(a / e, e / a);
  const cls = off < 2 ? "good" : off < 5 ? "warn" : "bad";
  const text = off < 1.05 ? "exact" : `${off.toFixed(1)}x ${e < a ? "under" : "over"}`;
  return <span className={`badge ${cls}`} title="estimated rows compared with real rows">{text}</span>;
}

function Node({ node, rootCost, depth }: { node: PlanNode; rootCost: number; depth: number }) {
  const [open, setOpen] = useState(true);
  const children = node.Plans ?? [];
  const total = node["Total Cost"];
  const own = Math.max(0, total - children.reduce((s, c) => s + c["Total Cost"], 0));   // cost of this node alone
  const share = rootCost > 0 ? (own / rootCost) * 100 : 0;
  const props = Object.entries(node).filter(([k]) => !SKIP.has(k));
  const rel = node["Relation Name"]
    ? `${node["Relation Name"]}${node.Alias && node.Alias !== node["Relation Name"] ? " " + node.Alias : ""}`
    : "";

  return (
    <div className="plan">
      <div className="node">
        <div className="node-head" onClick={() => setOpen(!open)}>
          <span className="node-type">{children.length > 0 ? (open ? "▾ " : "▸ ") : "• "}{node["Node Type"]}</span>
          {node["Index Name"] && <span className="node-meta">using {node["Index Name"]}</span>}
          {rel && <span className="node-rel">on {rel}</span>}
          <span className="node-meta">cost {cost(node["Startup Cost"])} .. {cost(total)}</span>
          <span className="node-meta">rows {rows(node["Plan Rows"])}</span>
          {node["Actual Rows"] !== undefined && <span className="node-meta">actual {rows(node["Actual Rows"])}</span>}
          {estimateBadge(node["Plan Rows"], node["Actual Rows"])}
        </div>
        {props.length > 0 && (
          <div className="node-props">
            {props.map(([k, v]) => <div key={k}><b>{k}:</b> {String(v)}</div>)}
          </div>
        )}
        <div className="bar" title={`${share.toFixed(1)}% of the total cost is spent in this node itself`}>
          <div style={{ width: `${Math.min(100, Math.max(share, 0.5))}%` }} />
        </div>
      </div>
      {open && children.length > 0 && (
        <div className="plan-children">
          {children.map((c, i) => <Node key={i} node={c} rootCost={rootCost} depth={depth + 1} />)}
        </div>
      )}
    </div>
  );
}

/** The physical plan as a tree of cards. The thin bar under a node = its own share of the total cost. */
export default function PlanTree({ plan }: { plan: PlanNode }) {
  return <Node node={plan} rootCost={plan["Total Cost"]} depth={0} />;
}