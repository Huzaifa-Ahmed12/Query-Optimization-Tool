import type { BenchJob, BenchOptions, Example, Health, OptimizeResult, SchemaTable } from "./types";

export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

/** An error with a message that can be shown to the user as it is. */
export class ApiError extends Error {
  kind: string;
  constructor(kind: string, message: string) {
    super(message);
    this.kind = kind;
  }
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_URL}${path}`, {
      ...init,
      headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
      cache: "no-store",
    });
  } catch {
    throw new ApiError("Offline", `Cannot reach the API at ${API_URL}. Is the backend running (uvicorn backend.app.main:app --port 8000)?`);
  }
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    // our own errors: {error, message}; FastAPI validation errors: {detail: [...]}
    if (body && typeof body.message === "string") throw new ApiError(body.error ?? "Error", body.message);
    if (body && Array.isArray(body.detail)) {
      throw new ApiError("Validation", body.detail.map((d: { loc?: unknown[]; msg: string }) => `${(d.loc ?? []).slice(1).join(".")}: ${d.msg}`).join("; "));
    }
    throw new ApiError("Error", `Request failed (${res.status})`);
  }
  return body as T;
}

const post = (body: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(body) });

export const getHealth = () => call<Health>("/api/health");
export const getSchema = () => call<{ tables: SchemaTable[] }>("/api/schema");
export const getExamples = () => call<{ examples: Example[] }>("/api/examples");
export const optimize = (sql: string, maxDp: number, analyze: boolean) =>
  call<OptimizeResult>("/api/optimize", post({ sql, max_dp: maxDp, analyze }));
export const startBenchmark = (opts: BenchOptions) => call<BenchJob>("/api/benchmark", post(opts));
export const getBenchmark = (id: string) => call<BenchJob>(`/api/benchmark/${id}`);