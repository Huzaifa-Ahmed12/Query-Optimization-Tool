"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useState } from "react";
import { getHealth } from "@/lib/api";
import type { Health } from "@/lib/types";

const LINKS = [
  { href: "/", label: "Optimizer" },
  { href: "/benchmark", label: "Benchmark" },
  { href: "/schema", label: "Schema & statistics" },
];

export default function Nav() {
  const path = usePathname();
  const [health, setHealth] = useState<Health | null>(null);
  const [offline, setOffline] = useState(false);

  useEffect(() => {
    let alive = true;
    const check = () =>
      getHealth()
        .then((h) => { if (alive) { setHealth(h); setOffline(false); } })
        .catch(() => { if (alive) { setHealth(null); setOffline(true); } });
    check();
    const timer = setInterval(check, 10000);
    return () => { alive = false; clearInterval(timer); };
  }, []);

  return (
    <nav className="nav">
      <div className="nav-inner">
        <span className="brand"><i className="logo" />Mini <span>Query Optimizer</span></span>
        {LINKS.map((l) => (
          <Link key={l.href} href={l.href} className={`link ${path === l.href ? "active" : ""}`}>{l.label}</Link>
        ))}
        <span className="spacer" />
        <div className="status">
          <span className="pill"><span className={`dot ${offline ? "err" : health ? "ok" : ""}`} />API {offline ? "offline" : health ? "online" : "..."}</span>
          <span className="pill"><span className={`dot ${health?.statistics_loaded ? "ok" : "err"}`} />statistics</span>
          <span className="pill" title={health?.database.error ?? ""}>
            <span className={`dot ${health?.database.connected ? "ok" : "err"}`} />
            {health?.database.connected ? health.database.server : "database"}
          </span>
        </div>
      </div>
    </nav>
  );
}