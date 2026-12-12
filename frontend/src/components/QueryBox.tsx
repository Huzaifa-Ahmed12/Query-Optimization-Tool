"use client";

import { useEffect, useState } from "react";
import { getExamples } from "@/lib/api";
import type { Example } from "@/lib/types";

type Props = { sql: string; onChange: (sql: string) => void };

/** SQL text area with one-click example queries. */
export default function QueryBox({ sql, onChange }: Props) {
  const [examples, setExamples] = useState<Example[]>([]);
  const [active, setActive] = useState<string | null>(null);

  useEffect(() => {
    getExamples().then((r) => setExamples(r.examples)).catch(() => setExamples([]));
  }, []);

  const current = examples.find((e) => e.id === active);

  return (
    <div>
      <div className="row" style={{ marginTop: 0 }}>
        <span className="muted">Examples:</span>
        {examples.map((e) => (
          <button key={e.id} className={`chip ${active === e.id ? "on" : ""}`}
                  onClick={() => { setActive(e.id); onChange(e.sql); }}>
            {e.title}
          </button>
        ))}
      </div>
      {current && <p className="muted" style={{ fontSize: 13 }}>{current.description}</p>}
      <textarea value={sql} spellCheck={false} onChange={(e) => { setActive(null); onChange(e.target.value); }}
                placeholder="SELECT ... FROM ... WHERE ..." />
    </div>
  );
}