"use client";

import { useEffect, useRef, useState } from "react";
import QueryBox from "@/components/QueryBox";
import { getBenchmark, startBenchmark } from "@/lib/api";
import { cost, seconds } from "@/lib/format";
import type { BenchJob, BenchVersion } from "@/lib/types";

const START = `SELECT c.name, SUM(oi.quantity * oi.unit_price) AS revenue
FROM order_items oi, customers c, orders o, products p
WHERE c.id = o.customer_id AND o.id = oi.order_id AND oi.product_id = p.id
  AND c.city = 'Karachi' AND p.category = 'Books' AND o.order_date >= DATE '2024-01-01'
GROUP BY c.name
ORDER BY revenue DESC
LIMIT 10`;

// only the three theme colors: paper (slow versions), accent (optimized), a paler paper (PostgreSQL)
const BAR_CLASS: Record<string, string> = { naive: "paper", as_written: "paper", optimized: "accent", postgresql: "mid" };

function Chart({ versions }: { versions: BenchVersion[] }) {
  const values = versions.map((v) => v.seconds_for_ranking).filter((v): v is number => !!v && v > 0);
  if (values.length === 0) return null;
  const floor = Math.min(...values) / 10;                         // log scale: the fastest bar is never empty
  const span = Math.log10(Math.max(...values) / floor) || 1;
  return (
    <div>
      {versions.map((v) => {
        const t = v.seconds_for_ranking;
        const width = t ? Math.max(4, (100 * Math.log10(t / floor)) / span) : 0;
        return (
          <div className="bench-row" key={v.key}>
            <div>
              <div style={{ fontWeight: 600 }}>{v.title}</div>
              <div className="muted" style={{ fontSize: 12 }}>{v.versus_optimized}</div>
            </div>
            <div className="bench-bar">
              {t ? <div className={v.timed_out ? "hatch" : BAR_CLASS[v.key] ?? "mid"} style={{ width: `${width}%` }}></div> : null}
            </div>
            <div className="mono" style={{ textAlign: "right" }}>
              {v.error ? "ERROR" : v.timed_out ? `> ${v.timeout} s` : seconds(v.median)}
            </div>
          </div>
        );
      })}
      <p className="muted" style={{ fontSize: 12 }}>Bar lengths use a logarithmic scale. A striped bar did not finish: its real time is at least the limit.</p>
    </div>
  );
}

export default function BenchmarkPage() {
  const [sql, setSql] = useState(START);
  const [repeats, setRepeats] = useState(3);
  const [timeout, setTimeoutS] = useState(30);
  const [naiveTimeout, setNaiveTimeout] = useState(10);
  const [includeNaive, setIncludeNaive] = useState(true);
  const [parallel, setParallel] = useState(false);
  const [job, setJob] = useState<BenchJob | null>(null);
  const [error, setError] = useState<string | null>(null);
  const timer = useRef<ReturnType<typeof setInterval> | null>(null);

  const running = job?.status === "running";

  function stopPolling() {
    if (timer.current) clearInterval(timer.current);
    timer.current = null;
  }
  useEffect(() => stopPolling, []);

  async function run() {
    setError(null);
    setJob(null);
    try {
      const first = await startBenchmark({ sql, repeats, timeout, naive_timeout: naiveTimeout, include_naive: includeNaive, parallel });
      setJob(first);
      timer.current = setInterval(async () => {
        try {
          const j = await getBenchmark(first.id);
          setJob(j);
          if (j.status !== "running") stopPolling();
        } catch (e) {
          stopPolling();
          setError(e instanceof Error ? e.message : String(e));
        }
      }, 1500);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  const result = job?.result;

  return (
    <div>
      <div className="hero"><span className="eyebrow">Real runtimes</span><h1>Benchmark</h1></div>
      <p className="sub">
        Runs the same query four ways on the real PostgreSQL database and measures the time. PostgreSQL is forced to keep our join order
        (<code>join_collapse_limit = 1</code>), so the timings show what the optimizer&apos;s decisions are worth.
      </p>

      <div className="card">
        <QueryBox sql={sql} onChange={setSql} />
        <div className="row">
          <label className="opt">Timed runs <input type="number" min={1} max={10} value={repeats} onChange={(e) => setRepeats(Number(e.target.value) || 1)} /></label>
          <label className="opt">Time limit (s) <input type="number" min={1} max={120} value={timeout} onChange={(e) => setTimeoutS(Number(e.target.value) || 30)} /></label>
          <label className="opt">Naive limit (s) <input type="number" min={1} max={120} value={naiveTimeout} onChange={(e) => setNaiveTimeout(Number(e.target.value) || 10)} /></label>
          <label className="opt"><input type="checkbox" checked={includeNaive} onChange={(e) => setIncludeNaive(e.target.checked)} /> include naive version</label>
          <label className="opt"><input type="checkbox" checked={parallel} onChange={(e) => setParallel(e.target.checked)} /> allow parallel workers</label>
          <span style={{ flex: 1 }} />
          <button className="primary" disabled={running || !sql.trim()} onClick={run}>{running ? "Running..." : "Run benchmark"}</button>
        </div>
        <p className="muted" style={{ fontSize: 13, margin: 0 }}>
          A bad query can take up to (time limit x (runs + 1)) seconds. Versions that hit the limit are stopped by PostgreSQL and reported as &quot;at least this slow&quot;.
        </p>
        {error && <div className="error">{error}</div>}
      </div>

      {job && (
        <div className="card">
          <h2>{running ? <><span className="spin" />Running ({job.elapsed.toFixed(0)} s)</> : job.status === "done" ? `Finished in ${job.elapsed.toFixed(1)} s` : "Failed"}</h2>
          <div className="steps">
            {job.versions.map((v) => {
              const st = job.steps[v.key];
              return (
                <div key={v.key} className={`step ${st}`}>
                  <div style={{ fontWeight: 600 }}>{st === "running" && <span className="spin" />}{v.title}</div>
                  <div className="muted" style={{ fontSize: 12 }}>
                    {st === "waiting" ? "waiting" : st === "running" ? "running..." : st === "done" ? "done" : st === "timed_out" ? "timed out" : "error"}
                  </div>
                </div>
              );
            })}
          </div>
          {job.status === "error" && <div className="error">{job.error}</div>}
        </div>
      )}

      {result && (
        <>
          <div className="card">
            <h2>Running time ({result.server ?? "PostgreSQL"}, median of {result.repeats} runs after 1 warm-up, parallel {result.parallel ? "on" : "off"})</h2>
            <Chart versions={result.versions} />
            {result.compared >= 2 && (result.same_rows
              ? <div className="ok-box">Result check passed: all {result.compared} versions that finished returned the same {result.rows} rows.</div>
              : <div className="warn">The versions returned different rows. (ORDER BY ... LIMIT with ties can cause this legitimately.)</div>)}
          </div>

          <div className="card">
            <h2>Estimated cost against real time</h2>
            <table>
              <thead><tr><th>Version</th><th className="num">Our cost</th><th className="num">PostgreSQL&apos;s estimate</th><th className="num">Time</th><th>Compared with optimized</th></tr></thead>
              <tbody>{result.versions.map((v) => (
                <tr key={v.key} className={v.key === "optimized" ? "best" : ""}>
                  <td>{v.title}</td><td className="num">{cost(v.our_cost)}</td><td className="num">{cost(v.pg_cost)}</td>
                  <td className="num">{v.error ? "ERROR" : v.timed_out ? `> ${v.timeout} s` : seconds(v.median)}</td>
                  <td>{v.versus_optimized}</td>
                </tr>
              ))}</tbody>
            </table>
            <p className="muted" style={{ fontSize: 13, marginTop: 10 }}>
              If the cost model is good, the ranking by estimated cost matches the ranking by real time.
              PostgreSQL still chooses the join algorithms itself, so this measures join order and filter pushdown.
            </p>
          </div>

          <div className="card">
            <h2>SQL that was executed</h2>
            {result.versions.map((v) => (
              <details key={v.key}>
                <summary>{v.title}{Object.keys(v.settings).length > 0 ? `  [SET ${Object.entries(v.settings).map(([k, x]) => `${k} = ${x}`).join(", ")}]` : ""}</summary>
                <div className="sqlbox"><pre>{v.sql}</pre></div>
                {v.error && <div className="error">{v.error}</div>}
              </details>
            ))}
          </div>
        </>
      )}
    </div>
  );
}