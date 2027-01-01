import { ReactNode } from "react";
import { ApiError } from "../api";

export function Badge({ kind, children, title }: { kind: string; children: ReactNode; title?: string }) {
  return (
    <span className={`badge badge-${kind}`} title={title}>
      {children}
    </span>
  );
}

const STATUS_KIND: Record<string, string> = {
  processed: "ok", succeeded: "ok", valid: "ok", pass: "ok", active: "ok", approved: "ok", resolved: "ok",
  accepted: "info", queued: "info", running: "info", pending_approval: "info", draft: "muted", validating: "info",
  inconclusive: "warn", warning: "warn", open: "warn", stale: "warn", expired: "warn", superseded: "muted",
  rolled_back: "muted", intervention_required: "bad", failed: "bad", fail: "bad", invalid: "bad", rejected: "bad",
  critical: "bad", stopped: "bad", ok: "ok",
};

export function Status({ value }: { value: string | null | undefined }) {
  if (!value) return <Badge kind="muted">unknown</Badge>;
  return <Badge kind={STATUS_KIND[value] ?? "muted"}>{value.replace(/_/g, " ")}</Badge>;
}

export function FixtureBadge({ show }: { show: boolean }) {
  return show ? (
    <Badge kind="fixture" title="Deterministic development fixture. Not a trained model and not a live LLM response.">
      FIXTURE
    </Badge>
  ) : null;
}

export function ErrorBox({ error }: { error: unknown }) {
  if (!error) return null;
  const e = error as ApiError;
  return (
    <div className="error" role="alert">
      <strong>{e.code ?? "Error"}</strong>: {e.message}
      {e.retryAfter ? <span> Retry after {e.retryAfter}s.</span> : null}
      {Array.isArray(e.details) && (
        <ul>
          {(e.details as { path: string; message: string }[]).slice(0, 10).map((d, i) => (
            <li key={i}>
              <code>{d.path}</code> {d.message}
            </li>
          ))}
        </ul>
      )}
      {e.requestId && <div className="muted small">request {e.requestId}</div>}
    </div>
  );
}

export function Loading({ what = "Loading" }: { what?: string }) {
  return <p className="muted" aria-live="polite">{what}…</p>;
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="empty">{children}</p>;
}

export function Card({ title, children, right }: { title: string; children: ReactNode; right?: ReactNode }) {
  return (
    <section className="card">
      <header>
        <h2>{title}</h2>
        {right}
      </header>
      {children}
    </section>
  );
}

export function KV({ items }: { items: [string, ReactNode][] }) {
  return (
    <dl className="kv">
      {items.map(([k, v]) => (
        <div key={k}>
          <dt>{k}</dt>
          <dd>{v}</dd>
        </div>
      ))}
    </dl>
  );
}

export function Json({ value }: { value: unknown }) {
  return <pre className="json">{JSON.stringify(value, null, 2)}</pre>;
}
