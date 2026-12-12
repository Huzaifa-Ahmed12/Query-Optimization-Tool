// Shapes of the JSON answers of the FastAPI backend.

export type PlanNode = {
  "Node Type": string;
  "Relation Name"?: string;
  Alias?: string;
  "Index Name"?: string;
  "Startup Cost": number;
  "Total Cost": number;
  "Plan Rows": number;
  "Plan Width": number;
  "Actual Rows"?: number;
  Plans?: PlanNode[];
  [key: string]: unknown;
};

export type LogicalNode = { label: string; children: LogicalNode[] };

export type RewriteStep = {
  rule: string;
  description: string;
  changed: boolean;
  before: string;
  after: string;
  before_tree: LogicalNode;
  after_tree: LogicalNode;
};

export type SearchInfo = {
  method: string;
  tables: number;
  groups_solved: number;
  joins_costed: number;
  ms: number;
  top_splits: { text: string; cost: number }[];
};

export type OptimizeResult = {
  sql: string;
  warnings: string[];
  tables: { name: string; alias: string }[];
  planning_ms: number;
  costs: {
    naive: number;
    as_written: number;
    optimized: number;
    naive_vs_optimized: number | null;
    as_written_vs_optimized: number | null;
  };
  join_order: { as_written: string | null; chosen: string | null; reordered: boolean };
  search: SearchInfo[];
  left_deep_orders: { order: string; cost: number }[];
  rewrite_steps: RewriteStep[];
  logical: { naive: string; rewritten: string; naive_tree: LogicalNode; rewritten_tree: LogicalNode };
  plans: { naive: PlanNode; as_written: PlanNode; optimized: PlanNode };
  explain_text: string;
  explain_text_verbose: string;
  naive_explain_text: string;
  analyzed: boolean;
  analyze_error: string | null;
};

export type Example = { id: string; title: string; description: string; sql: string };

export type Health = {
  status: string;
  statistics_loaded: boolean;
  statistics_file: string;
  database: { connected: boolean; server: string | null; error: string | null };
};

export type SchemaTable = {
  name: string;
  row_count: number | null;
  page_count: number | null;
  columns: { name: string; type: string | null; distinct: number | null; nulls: number | null; min: unknown; max: unknown }[];
  indexes: { name: string; columns: string[]; unique: boolean; primary: boolean }[];
};

export type BenchVersion = {
  key: string;
  title: string;
  sql: string;
  settings: Record<string, number>;
  timeout: number;
  our_cost: number | null;
  pg_cost: number | null;
  times: number[];
  median: number | null;
  timed_out: boolean;
  error: string | null;
  rows: number | null;
  digest: string | null;
  finished: boolean;
  seconds_for_ranking: number | null;
  versus_optimized: string;
};

export type BenchJob = {
  id: string;
  status: "running" | "done" | "error";
  current: string | null;
  elapsed: number;
  steps: Record<string, "waiting" | "running" | "done" | "timed_out" | "error">;
  versions: { key: string; title: string; timeout: number; our_cost: number | null; sql: string; settings: Record<string, number> }[];
  result: {
    server: string | null;
    repeats: number;
    parallel: boolean;
    versions: BenchVersion[];
    same_rows: boolean;
    compared: number;
    rows: number | null;
  } | null;
  error: string | null;
};

export type BenchOptions = {
  sql: string;
  repeats: number;
  timeout: number;
  naive_timeout: number;
  include_naive: boolean;
  parallel: boolean;
};