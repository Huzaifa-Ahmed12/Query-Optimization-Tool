import type { LogicalNode } from "@/lib/types";

function kind(label: string): string {
  if (label.startsWith("Scan")) return "scan";
  if (label.startsWith("Filter")) return "filter";
  if (label.includes("Join")) return "join";
  return "";
}

function Item({ node }: { node: LogicalNode }) {
  return (
    <li>
      <span className={`lbl ${kind(node.label)}`}>{node.label}</span>
      {node.children.length > 0 && <ul>{node.children.map((c, i) => <Item key={i} node={c} />)}</ul>}
    </li>
  );
}

/** A logical plan (before the physical algorithms are chosen) as an indented tree. */
export default function LogicalTree({ tree }: { tree: LogicalNode }) {
  return <ul className="ltree"><Item node={tree} /></ul>;
}