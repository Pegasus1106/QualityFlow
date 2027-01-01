import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";
import { Session, api, fmt } from "../api";
import { Badge, Card, Empty, ErrorBox, Json, Loading, Status } from "../components/ui";

function Investigation({ inv }: { inv: any }) {
  const r = inv.result;
  if (!r) return <p><Status value={inv.status} /> investigation {inv.status}…</p>;
  const ev = (ids: string[] = []) => ids.map((id) => <code key={id} className="cite" title={JSON.stringify(r.evidence?.[id]?.scope)}>{id}</code>);
  return (
    <div className="investigation">
      <p>
        <Status value={inv.status} /> {inv.is_fixture ? <Badge kind="fixture" title="Deterministic rules replayed; not a live model response">FIXTURE ASSISTANT</Badge> : <Badge kind="info">{inv.provider}</Badge>}
        {r.abstained && <Badge kind="warn">abstained</Badge>} <span className="muted">{fmt.time(inv.created_at)}</span>
      </p>
      <p><strong>{r.summary}</strong></p>
      <h4>Observations</h4>
      <ul>{r.observations?.map((o: any, i: number) => <li key={i}>{o.text} {ev(o.evidence_ids)}</li>)}</ul>
      <h4>Hypotheses</h4>
      {r.hypotheses?.length ? <ul>{r.hypotheses.map((h: any, i: number) => <li key={i}><Badge kind="muted">{h.confidence}</Badge> {h.text} {ev(h.evidence_ids)}</li>)}</ul> : <Empty>None offered.</Empty>}
      <h4>Missing evidence</h4>
      {r.missing_evidence?.length ? <ul className="warn">{r.missing_evidence.map((m: string, i: number) => <li key={i}>{m}</li>)}</ul> : <Empty>None reported.</Empty>}
      <h4>Proposed next steps</h4>
      <ul>{r.proposed_next_steps?.map((s: any, i: number) => <li key={i}>{s.text} {s.proposal_id && <Link to="/releases">draft {fmt.short(s.proposal_id)}</Link>} {ev(s.evidence_ids)}</li>)}</ul>
      {r.untrusted_content_flags?.length > 0 && (
        <div className="warn"><strong>Untrusted instruction-like text ignored:</strong><ul>{r.untrusted_content_flags.map((f: string, i: number) => <li key={i}><code>{f}</code></li>)}</ul></div>
      )}
      <details><summary>Tool calls ({inv.tool_calls.length}){r.denied_tool_calls?.length ? `, ${r.denied_tool_calls.length} denied` : ""}</summary>
        <table className="small"><tbody>{inv.tool_calls.map((c: any) => <tr key={c.evidence_id}><td><code>{c.evidence_id}</code></td><td>{c.tool}</td><td>{c.ok ? "ok" : c.error}</td></tr>)}</tbody></table>
      </details>
      <details><summary>Evidence</summary><Json value={r.evidence} /></details>
    </div>
  );
}

export default function Incidents({ session }: { session: Session }) {
  const { id } = useParams();
  const qc = useQueryClient();
  const list = useQuery({ queryKey: ["incidents"], queryFn: () => api("/incidents"), refetchInterval: 5000 });
  const sel = id ?? list.data?.items?.[0]?.id;
  const detail = useQuery({ queryKey: ["incident", sel], queryFn: () => api(`/incidents/${sel}`), enabled: !!sel,
    refetchInterval: (q) => (q.state.data?.investigations?.some((i: any) => ["queued", "running"].includes(i.status)) ? 1500 : 5000) });
  const investigate = useMutation({ mutationFn: () => api(`/incidents/${sel}/investigations`, { method: "POST" }), onSuccess: () => qc.invalidateQueries({ queryKey: ["incident", sel] }) });
  const resolve = useMutation({ mutationFn: () => api(`/incidents/${sel}/resolve`, { method: "POST" }), onSuccess: () => { qc.invalidateQueries({ queryKey: ["incidents"] }); qc.invalidateQueries({ queryKey: ["incident", sel] }); } });
  const canWrite = session.tenant.role !== "viewer";
  return (
    <div className="grid two">
      <Card title="Incidents">
        {list.isLoading ? <Loading /> : list.error ? <ErrorBox error={list.error} /> : list.data.items.length === 0 ? <Empty>No incidents. The detector opens one when a candidate's error rate or latency regresses.</Empty> : (
          <table><thead><tr><th>Opened</th><th>Title</th><th>Severity</th><th>Status</th></tr></thead>
            <tbody>{list.data.items.map((i: any) => (
              <tr key={i.id} className={i.id === sel ? "sel" : ""}><td>{fmt.time(i.opened_at)}</td><td><Link to={`/incidents/${i.id}`}>{i.title}</Link></td><td><Status value={i.severity} /></td><td><Status value={i.status} /></td></tr>
            ))}</tbody></table>
        )}
      </Card>
      {sel && (
        <Card title="Incident detail" right={detail.data && <Status value={detail.data.status} />}>
          {detail.isLoading ? <Loading /> : detail.error ? <ErrorBox error={detail.error} /> : (
            <>
              <h3>{detail.data.title}</h3>
              <p className="muted">{detail.data.kind} · opened {fmt.time(detail.data.opened_at)}</p>
              <details open><summary>Detector evidence</summary><Json value={detail.data.evidence} /></details>
              {canWrite && (
                <div className="row">
                  <button onClick={() => investigate.mutate()} disabled={investigate.isPending}>Request bounded investigation</button>
                  {detail.data.status !== "resolved" && <button className="secondary" onClick={() => resolve.mutate()}>Mark resolved</button>}
                </div>
              )}
              <p className="muted small">The assistant can read allowlisted diagnostics and draft one proposal. It cannot approve, execute, restart, or run code.</p>
              <ErrorBox error={investigate.error || resolve.error} />
              {detail.data.investigations.map((inv: any) => <Investigation key={inv.id} inv={inv} />)}
              {detail.data.proposals.length > 0 && <p>Proposals from this incident: {detail.data.proposals.map((p: any) => <span key={p.id}><Status value={p.status} /> {p.action_type} </span>)} — review on <Link to="/releases">Releases</Link>.</p>}
              <h4>Timeline</h4>
              <ul className="small">{detail.data.timeline.map((t: any, i: number) => <li key={i}>{t.at ? fmt.time(t.at) : ""} {t.event} {t.provider ? `(${t.provider})` : ""}</li>)}</ul>
            </>
          )}
        </Card>
      )}
    </div>
  );
}
