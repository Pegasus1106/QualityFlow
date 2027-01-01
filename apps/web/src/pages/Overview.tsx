import { useQuery } from "@tanstack/react-query";
import { api, fmt } from "../api";
import { Badge, Card, Empty, ErrorBox, FixtureBadge, KV, Loading, Status } from "../components/ui";

export default function Overview() {
  const q = useQuery({ queryKey: ["overview"], queryFn: () => api("/ops/overview"), refetchInterval: 3000 });
  if (q.isLoading) return <Loading />;
  if (q.error) return <ErrorBox error={q.error} />;
  const o = q.data;
  const snap = o.policy?.snapshot;
  return (
    <div className="grid">
      {q.isError && <p className="warn">Data may be stale: last refresh failed.</p>}
      <Card title="Alerts">
        {o.alerts.length === 0 ? <Empty>No active alerts.</Empty> : (
          <ul className="alerts">
            {o.alerts.map((a: any, i: number) => (
              <li key={i}><Status value={a.severity} /> <strong>{a.code}</strong> {a.message} {a.runbook && <span className="muted">({a.runbook})</span>}</li>
            ))}
          </ul>
        )}
      </Card>
      <Card title="Ingestion" right={<Status value={o.backlog.level} />}>
        <KV items={[
          ["Events accepted (total)", o.events_total],
          ["Delivery mode", o.delivery_mode],
          ["Undelivered (all tenants)", `${o.backlog.pending} (warn ≥ ${o.backlog.warning_pending}, stop ≥ ${o.backlog.stop_pending})`],
          ["Oldest undelivered", `${o.backlog.oldest_age_s}s (warn > ${o.backlog.warning_age_s}s)`],
          ["Receipts", Object.entries(o.receipts).map(([k, v]) => `${k}: ${v}`).join(" · ") || "none"],
          ["Dead-lettered", o.dlq_records],
          ["Last accepted", fmt.time(o.last_accepted_at)],
        ]} />
      </Card>
      <Card title="Active release policy">
        {snap ? (
          <KV items={[
            ["Generation", o.policy.generation],
            ["Champion", <>{snap.champion.name}:v{snap.champion.version} <FixtureBadge show={snap.champion.is_fixture} /></>],
            ["Candidate", snap.candidate ? `${snap.candidate.name}:v${snap.candidate.version} at ${snap.candidate_percent}%` : "none"],
            ["Activated", fmt.time(o.policy.activated_at)],
          ]} />
        ) : <Empty>No release policy.</Empty>}
        {o.demo_faults.length > 0 && <p><Badge kind="bad">DEMO FAULT ACTIVE</Badge> injected latency/errors are labeled test faults.</p>}
      </Card>
      <Card title="Scoring (last 5 minutes)">
        {o.scoring_5m.length === 0 ? <Empty>No predictions in the last 5 minutes. A quiet simulator is not an incident.</Empty> : (
          <table>
            <thead><tr><th>Model</th><th>Cohort</th><th>Predictions</th><th>p95 end-to-end</th><th>p95 scoring</th><th>Fault-injected</th></tr></thead>
            <tbody>
              {o.scoring_5m.map((s: any) => (
                <tr key={s.model_version_id + s.cohort}>
                  <td>{s.label} <FixtureBadge show={s.is_fixture} /></td><td>{s.cohort}</td><td>{s.predictions}</td>
                  <td>{fmt.ms(s.p95_e2e_ms)}</td><td>{fmt.ms(s.p95_score_ms)}</td><td>{s.fault_injected}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {o.errors_5m.length > 0 && (
          <p className="warn">Scoring errors: {o.errors_5m.map((e: any) => `${e.error_type}×${e.n}${e.fault_injected ? " (demo fault)" : ""}`).join(", ")}</p>
        )}
      </Card>
      <Card title="Labels (delayed outcomes)">
        <KV items={[
          ["Predictions", o.labels.predictions],
          ["With arrived labels", o.labels.labeled],
          ["Coverage", fmt.pct(o.labels.coverage)],
          ["Average label delay", o.labels.avg_label_delay_s == null ? "—" : `${o.labels.avg_label_delay_s.toFixed(0)} s`],
          ["Agreement on labeled", o.labels.coverage && o.labels.coverage >= 0.5 ? fmt.pct(o.labels.agreement_on_labeled) : "not shown: label coverage below 50%"],
        ]} />
        <p className="muted small">{o.labels.note}</p>
      </Card>
      <Card title="Assistant">
        <KV items={[
          ["Paid LLM calls", o.assistant.paid_llm_enabled ? <Badge kind="warn">enabled</Badge> : <Badge kind="ok">disabled (deterministic fixture)</Badge>],
          ["Budget", o.assistant.budget ? `${o.assistant.budget.period}: spent $${o.assistant.budget.spent_usd}, reserved $${o.assistant.budget.reserved_usd} of $${o.assistant.budget.limit_usd}` : "not configured"],
          ["Open incidents", o.open_incidents],
        ]} />
      </Card>
    </div>
  );
}
