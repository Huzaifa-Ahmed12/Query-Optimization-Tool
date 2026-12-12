"use client";

import { useEffect, useState } from "react";
import { getSchema } from "@/lib/api";
import { rows } from "@/lib/format";
import type { SchemaTable } from "@/lib/types";

export default function SchemaPage() {
  const [tables, setTables] = useState<SchemaTable[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    getSchema().then((r) => setTables(r.tables)).catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, []);

  return (
    <div>
      <div className="hero"><span className="eyebrow">What the optimizer knows</span><h1>Schema &amp; statistics</h1></div>
      <p className="sub">What the optimizer knows about the database (collected once by <code>collect_stats</code> and stored in <code>stats.json</code>). The cost model is only as good as these numbers.</p>
      {error && <div className="error">{error}</div>}
      {!tables && !error && <p className="muted">Loading...</p>}
      {tables?.map((t) => (
        <div className="card" key={t.name}>
          <h2>{t.name} <span className="muted" style={{ fontWeight: 400 }}>— {rows(t.row_count)} rows, {rows(t.page_count)} pages</span></h2>
          <table>
            <thead><tr><th>Column</th><th>Type</th><th className="num">Distinct values</th><th className="num">NULLs</th><th>Min</th><th>Max</th></tr></thead>
            <tbody>{t.columns.map((c) => (
              <tr key={c.name}>
                <td className="mono">{c.name}</td><td className="muted">{c.type ?? "-"}</td>
                <td className="num">{rows(c.distinct)}</td><td className="num">{rows(c.nulls)}</td>
                <td className="mono">{c.min === null || c.min === undefined ? "-" : String(c.min)}</td>
                <td className="mono">{c.max === null || c.max === undefined ? "-" : String(c.max)}</td>
              </tr>
            ))}</tbody>
          </table>
          <div style={{ marginTop: 10 }}>
            <span className="muted">Indexes: </span>
            {t.indexes.length === 0 ? <span className="muted">none</span> : t.indexes.map((ix) => (
              <span key={ix.name} className="badge" style={{ marginRight: 6 }}>
                {ix.name} ({ix.columns.join(", ")}){ix.primary ? " primary" : ix.unique ? " unique" : ""}
              </span>
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}