import { FormEvent, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Session, api, fmt, newKey } from "../api";
import { Badge, Card, Empty, ErrorBox, FixtureBadge, Json, KV, Loading, Status } from "../components/ui";

function ProposalRow({ p, session }: { p: any; session: Session }) {
  const qc = useQueryClient();
  const refresh = () => ["proposals", "policy", "policies", "overview"].forEach((k) => qc.invalidateQueries({ queryKey: [k] }));
  const decide = useMutation({ mutationFn: (decision: string) => api("/approvals", { body: { proposal_id: p.id, content_digest: p.content_digest, decision } }), onSuccess: refresh });
  const exec = useMutation({ mutationFn: () => api(`/actions/${p.id}/execute`, { method: "POST" }), onSuccess: refresh, onError: refresh });
  const submit = useMutation({ mutationFn: () => api(`/release-proposals/${p.id}/submit`, { method: "POST" }), onSuccess: refresh });
  const t = p.content.target;
  const isAdmin = session.tenant.role === "admin";
  return (
    <details className="proposal">
      <summary>
        <Status value={p.status} /> <strong>{p.action_type}</strong> {p.proposed_via === "assistant" && <Badge kind="fixture">assistant draft</Badge>}
        {" "}expected gen {p.expected_generation} · {p.content.reason} · <span className="muted">{fmt.time(p.created_at)}</span>
        {p.evaluation_verdict && p.evaluation_verdict !== "pass" && <Badge kind="warn">gate {p.evaluation_verdict}: exception recorded</Badge>}
      </summary>
      <KV items={[
        ["Digest (what the approval binds)", <code>{p.content_digest}</code>],
        ["Expires", fmt.time(p.expires_at)],
        ["Target", <code className="small">{JSON.stringify(t)}</code>],
      ]} />
      <div className="row">
        {p.status === "draft" && session.tenant.role !== "viewer" && <button onClick={() => submit.mutate()}>Review done: submit for approval</button>}
        {p.status === "pending_approval" && isAdmin && <>
          <button onClick={() => decide.mutate("approved")}>Approve exact content</button>
          <button className="secondary" onClick={() => decide.mutate("rejected")}>Reject</button>
        </>}
        {(p.status === "approved" || p.status === "active") && isAdmin && <button onClick={() => exec.mutate()}>{p.status === "active" ? "Execute again (idempotent)" : "Execute"}</button>}
      </div>
      <ErrorBox error={decide.error || exec.error || submit.error} />
      {exec.data && <p className={exec.data.idempotent_replay ? "muted" : "ok"}>{exec.data.idempotent_replay ? "Already executed: returned the existing result." : `Activated generation ${exec.data.generation ?? ""}`}</p>}
      {p.attempts.length > 0 && (
        <table className="small"><thead><tr><th>Attempt</th><th>Outcome</th><th>Reason</th></tr></thead>
          <tbody>{p.attempts.map((a: any, i: number) => <tr key={i}><td>{fmt.time(a.created_at)}</td><td><Status value={a.outcome} /></td><td>{a.reason}</td></tr>)}</tbody></table>
      )}
    </details>
  );
}

export default function Releases({ session }: { session: Session }) {
  const qc = useQueryClient();
  const policy = useQuery({ queryKey: ["policy"], queryFn: () => api("/release-policies/current"), refetchInterval: 5000 });
  const policies = useQuery({ queryKey: ["policies"], queryFn: () => api("/release-policies") });
  const proposals = useQuery({ queryKey: ["proposals"], queryFn: () => api("/release-proposals"), refetchInterval: 5000 });
  const models = useQuery({ queryKey: ["models"], queryFn: () => api("/models") });
  const faults = useQuery({ queryKey: ["faults"], queryFn: () => api("/demo/faults") });
  const [form, setForm] = useState({ action_type: "release_change", candidate_version_id: "", candidate_percent: 10, champion_version_id: "", reason: "", gate_exception_reason: "" });
  const propose = useMutation({
    mutationFn: () => {
      const body: any = { action_type: form.action_type, reason: form.reason || `${form.action_type} via UI` };
      if (form.action_type === "release_change") {
        if (form.candidate_version_id) { body.candidate_version_id = form.candidate_version_id; body.candidate_percent = form.candidate_percent; }
        if (form.champion_version_id) body.champion_version_id = form.champion_version_id;
        if (form.gate_exception_reason) body.gate_exception_reason = form.gate_exception_reason;
      } else if (form.champion_version_id) body.champion_version_id = form.champion_version_id;
      return api("/release-proposals", { body, idempotencyKey: newKey("proposal") });
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: ["proposals"] }),
  });
  const [fault, setFault] = useState({ latency_ms: 800, error_rate: 0.3 });
  const inject = useMutation({ mutationFn: (mid: string) => api("/demo/faults", { body: { model_version_id: mid, ...fault } }), onSuccess: () => qc.invalidateQueries({ queryKey: ["faults"] }) });
  const clear = useMutation({ mutationFn: (mid: string) => api(`/demo/faults/${mid}`, { method: "DELETE" }), onSuccess: () => qc.invalidateQueries({ queryKey: ["faults"] }) });

  const snap = policy.data?.snapshot;
  const trained = (models.data?.items ?? []).filter((m: any) => !m.is_fixture);
  return (
    <div className="grid two">
      <Card title="Current policy">
        {policy.isLoading ? <Loading /> : policy.error ? <ErrorBox error={policy.error} /> : (
          <KV items={[
            ["Generation", policy.data.generation],
            ["Champion", <>{snap.champion.name}:v{snap.champion.version} <code>{snap.champion.sha256.slice(0, 12)}</code> <FixtureBadge show={snap.champion.is_fixture} /></>],
            ["Candidate", snap.candidate ? <>{snap.candidate.name}:v{snap.candidate.version} <code>{snap.candidate.sha256.slice(0, 12)}</code></> : "none"],
            ["Candidate share", `${policy.data.candidate_percent}% of simulated devices (stable hash cohort)`],
            ["Approved action", policy.data.action_id ? <code>{fmt.short(policy.data.action_id)}</code> : "seed bootstrap"],
          ]} />
        )}
        <p className="muted small">A controlled rollout over simulated devices, not a randomized experiment. Already accepted events keep their pinned version after any change.</p>
      </Card>
      <Card title="Policy history">
        {policies.data?.items?.length ? (
          <table><thead><tr><th>Gen</th><th>Champion</th><th>Candidate</th><th>%</th><th>Assignments</th><th>Activated</th></tr></thead>
            <tbody>{policies.data.items.map((p: any) => (
              <tr key={p.id}><td>{p.generation}</td><td>{p.snapshot.champion.name}:v{p.snapshot.champion.version}</td>
                <td>{p.snapshot.candidate ? `${p.snapshot.candidate.name}:v${p.snapshot.candidate.version}` : "—"}</td><td>{p.candidate_percent}</td><td>{p.assignments}</td><td>{fmt.time(p.activated_at)}</td></tr>
            ))}</tbody></table>
        ) : <Empty>No history.</Empty>}
      </Card>
      {session.tenant.role !== "viewer" && (
        <Card title="Propose a change">
          <form onSubmit={(e: FormEvent) => { e.preventDefault(); propose.mutate(); }}>
            <div className="row">
              <label>Action <select value={form.action_type} onChange={(e) => setForm({ ...form, action_type: e.target.value })}>
                <option value="release_change">canary / promote</option><option value="rollback">rollback</option></select></label>
              {form.action_type === "release_change" && <>
                <label>Candidate <select value={form.candidate_version_id} onChange={(e) => setForm({ ...form, candidate_version_id: e.target.value })}>
                  <option value="">(none: promote champion only)</option>
                  {trained.map((m: any) => <option key={m.id} value={m.id}>{m.name}:v{m.version} ({m.verdict ?? "no eval"})</option>)}</select></label>
                <label>Percent <select value={form.candidate_percent} onChange={(e) => setForm({ ...form, candidate_percent: +e.target.value })}><option>10</option><option>25</option><option>50</option></select></label>
              </>}
              <label>{form.action_type === "rollback" ? "Roll back to champion" : "Champion"} <select value={form.champion_version_id} onChange={(e) => setForm({ ...form, champion_version_id: e.target.value })}>
                <option value="">(current champion)</option>
                {(models.data?.items ?? []).map((m: any) => <option key={m.id} value={m.id}>{m.name}:v{m.version}</option>)}</select></label>
            </div>
            <label>Reason <input value={form.reason} onChange={(e) => setForm({ ...form, reason: e.target.value })} /></label>
            {form.action_type === "release_change" && <label>Gate exception reason (demo only; failed/inconclusive gates stay visible) <input value={form.gate_exception_reason} onChange={(e) => setForm({ ...form, gate_exception_reason: e.target.value })} /></label>}
            <button disabled={propose.isPending}>Create proposal</button>
          </form>
          <ErrorBox error={propose.error} />
          {propose.error && (propose.error as any).details?.gates && <Json value={(propose.error as any).details.gates} />}
        </Card>
      )}
      <Card title="Proposals and approvals">
        {proposals.isLoading ? <Loading /> : proposals.data?.items?.length ? proposals.data.items.map((p: any) => <ProposalRow key={p.id} p={p} session={session} />) : <Empty>No proposals.</Empty>}
      </Card>
      {session.tenant.role === "admin" && session.tenant.is_demo && (
        <Card title="Demo fault injection" right={<Badge kind="bad">DEMO FAULTS</Badge>}>
          <p className="muted small">Injected faults are labeled test conditions on one model version, never a measured failure of a real model.</p>
          <div className="row">
            <label>Latency ms <input type="number" value={fault.latency_ms} onChange={(e) => setFault({ ...fault, latency_ms: +e.target.value })} /></label>
            <label>Error rate <input type="number" step="0.05" value={fault.error_rate} onChange={(e) => setFault({ ...fault, error_rate: +e.target.value })} /></label>
          </div>
          {snap?.candidate && <button onClick={() => inject.mutate(snap.candidate.id)}>Inject on candidate {snap.candidate.name}:v{snap.candidate.version}</button>}
          {faults.data?.items?.map((f: any) => <div key={f.model_version_id}>Active on <code>{fmt.short(f.model_version_id)}</code> ({f.latency_ms} ms, {f.error_rate}) <button className="secondary" onClick={() => clear.mutate(f.model_version_id)}>Clear</button></div>)}
          <ErrorBox error={inject.error || clear.error} />
        </Card>
      )}
    </div>
  );
}
