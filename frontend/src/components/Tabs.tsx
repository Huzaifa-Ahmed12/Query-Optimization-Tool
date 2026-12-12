"use client";

type Props<T extends string> = { tabs: { id: T; label: string }[]; active: T; onChange: (id: T) => void };

export default function Tabs<T extends string>({ tabs, active, onChange }: Props<T>) {
  return (
    <div className="tabs">
      {tabs.map((t) => (
        <button key={t.id} className={`tab ${active === t.id ? "on" : ""}`} onClick={() => onChange(t.id)}>{t.label}</button>
      ))}
    </div>
  );
}