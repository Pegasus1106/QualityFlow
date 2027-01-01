export type Role = "viewer" | "engineer" | "admin";

export interface Session {
  token: string;
  expires_at: string;
  user: { id: string; username: string; display_name: string };
  tenant: { id: string; slug: string; name: string; is_demo: boolean; role: Role };
}

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public details?: unknown,
    public requestId?: string,
    public retryAfter?: number,
  ) {
    super(message);
  }
}

const KEY = "qf.session";

export function loadSession(): Session | null {
  const raw = sessionStorage.getItem(KEY);
  if (!raw) return null;
  const s = JSON.parse(raw) as Session;
  return new Date(s.expires_at).getTime() > Date.now() ? s : null;
}

export function saveSession(s: Session | null): void {
  if (s) sessionStorage.setItem(KEY, JSON.stringify(s));
  else sessionStorage.removeItem(KEY);
}

export function newKey(prefix = "ui"): string {
  return `${prefix}-${crypto.randomUUID()}`;
}

interface Opts {
  method?: string;
  body?: unknown;
  form?: FormData;
  idempotencyKey?: string;
  signal?: AbortSignal;
}

export async function api<T = any>(path: string, opts: Opts = {}): Promise<T> {
  const s = loadSession();
  const headers: Record<string, string> = {};
  if (s) headers.Authorization = `Bearer ${s.token}`;
  if (opts.idempotencyKey) headers["Idempotency-Key"] = opts.idempotencyKey;
  let body: BodyInit | undefined;
  if (opts.form) body = opts.form;
  else if (opts.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(opts.body);
  }
  let res: Response;
  try {
    res = await fetch(`/api/v1${path}`, { method: opts.method ?? (body ? "POST" : "GET"), headers, body, signal: opts.signal });
  } catch (e) {
    if ((e as Error).name === "AbortError") throw e;
    throw new ApiError(0, "NETWORK", "The API is unreachable. Nothing was confirmed as accepted.");
  }
  const rid = res.headers.get("X-Request-Id") ?? undefined;
  const text = await res.text();
  let data: any = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    throw new ApiError(res.status, res.status >= 500 ? "DEPENDENCY_UNAVAILABLE" : "ERROR",
      `Unexpected non-JSON response (HTTP ${res.status}) from the gateway. Nothing was confirmed.`, undefined, rid);
  }
  if (!res.ok) {
    const err = data?.error ?? {};
    if (res.status === 401) saveSession(null);
    throw new ApiError(res.status, err.code ?? "ERROR", err.message ?? res.statusText, err.details, rid,
      Number(res.headers.get("Retry-After")) || undefined);
  }
  return data as T;
}

export const fmt = {
  pct: (v: number | null | undefined, d = 1) => (v === null || v === undefined ? "—" : `${(v * 100).toFixed(d)}%`),
  num: (v: number | null | undefined, d = 3) => (v === null || v === undefined ? "—" : v.toFixed(d)),
  ms: (v: number | null | undefined) => (v === null || v === undefined ? "—" : `${v.toFixed(0)} ms`),
  time: (v: string | null | undefined) => (v ? new Date(v).toLocaleString() : "—"),
  short: (v: string | null | undefined) => (v ? v.slice(0, 8) : "—"),
};
