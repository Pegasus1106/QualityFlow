import { FormEvent, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Session, api, fmt, newKey } from "../api";
import { Card, Empty, ErrorBox, FixtureBadge, Json, KV, Loading, Status } from "../components/ui";

const FEATURES = [
  ["air_temperature_k", "Air temperature [K]", 298.1],
  ["process_temperature_k", "Process temperature [K]", 308.6],
  ["rotational_speed_rpm", "Rotational speed [rpm]", 1551],
  ["torque_nm", "Torque [Nm]", 42.8],
  ["tool_wear_min", "Tool wear [min]", 0],
] as const;

function freshEvent() {
  return {
    event_id: crypto.randomUUID(),
    device_id: `sim-device-${String(Math.floor(Math.random() * 50)).padStart(4, "0")}`,
    type: "M",
    ...Object.fromEntries(FEATURES.map(([k, , v]) => [k, String(v)])),
  } as Record<string, string>;
}

export default function Live({ session }: { session: Session }) {
  const qc = useQueryClient();
  const [form, setForm] = useState<Record<string, string>>(freshEvent());
  const [extra, setExtra] = useState("");
  const [submitted, setSubmitted] = useState<any>(null);
  const canWrite = session.tenant.role !== "viewer";
  const receipts = useQuery({ queryKey: ["receipts"], queryFn: () => api("/receipts?limit=25"), refetchInterval: 2000 });
  const datasets = useQuery({ queryKey: ["datasets"], queryFn: () => api("/datasets"), enabled: canWrite });

  const submit = useMutation({
    mutationFn: () => {
      const features: Record<string, unknown> = { type: form.type };
      for (const [k] of FEATURES) features[k] = form[k] === "" ? undefined : Number(form[k]);
      if (extra.trim()) Object.assign(features, JSON.parse(extra));
      return api("/events", {
        body: { schema_version: 1, event_id: form.event_id, device_id: form.device_id,
                observed_at: new Date().toISOString(), features },
      });
    },
    onSuccess: (r) => { setSubmitted(r); qc.invalidateQueries({ queryKey: ["receipts"] }); },
  });
  // Poll the submitted receipt until it reaches a final state, so the card never shows a stale status.
  const live = useQuery({
    queryKey: ["receipt", submitted?.receipt_id],
    queryFn: () => api(`/receipts/${submitted.receipt_id}`),
    enabled: !!submitted,
    refetchInterval: (q) => (["processed", "intervention_required"].includes(q.state.data?.status) ? false : 1000),
  });
  const last = submitted ? { ...submitted, ...(live.data ?? {}), duplicate: submitted.duplicate } : null;

  const [replay, setReplay] = useState({ start_row: 8000, end_row: 8500, rate_per_s: 25 });
  const startReplay = useMutation({
    mutationFn: () => api("/replays", {
      body: { dataset_id: datasets.data?.items?.find((d: any) => d.status === "valid")?.id, ...replay, labels: "after_replay" },
      idempotencyKey: newKey("replay"),
    }),
  });

  return (
    <div className="grid two">
      <Card title="Submit one simulated reading">
        {!canWrite ? <p className="muted">Viewers can watch receipts but cannot submit events.</p> : (
          <form onSubmit={(e: FormEvent) => { e.preventDefault(); submit.mutate(); }}>
            <div className="row">
              <label>Event ID <input value={form.event_id} onChange={(e) => setForm({ ...form, event_id: e.target.value })} /></label>
              <label>Device <input value={form.device_id} onChange={(e) => setForm({ ...form, device_id: e.target.value })} /></label>
              <label>Type
                <select value={form.type} onChange={(e) => setForm({ ...form, type: e.target.value })}>
                  <option>L</option><option>M</option><option>H</option><option value="X">X (invalid)</option>
                </select>
              </label>
            </div>
            <div className="row">
              {FEATURES.map(([k, label]) => (
                <label key={k}>{label}<input value={form[k]} onChange={(e) => setForm({ ...form, [k]: e.target.value })} inputMode="decimal" /></label>
              ))}
            </div>
            <label>Extra feature keys (JSON, to test rejection) <input value={extra} placeholder='{"machine_failure": 1}' onChange={(e) => setExtra(e.target.value)} /></label>
            <div className="row">
              <button type="submit" disabled={submit.isPending}>Submit</button>
              <button type="button" className="secondary" onClick={() => { setForm(freshEvent()); setSubmitted(null); submit.reset(); }}>New event ID</button>
              <span className="muted small">Resubmitting the same ID with the same content returns the original receipt; changed content returns 409.</span>
            </div>
          </form>
        )}
        <ErrorBox error={submit.error} />
        {last && (
          <div className="receipt">
            <h3>Receipt {last.duplicate && <span className="badge badge-info">original receipt (duplicate)</span>}</h3>
            <KV items={[["Status", <Status value={last.status} />], ["Receipt ID", <code>{last.receipt_id}</code>],
              ["Model", <>{last.model_version.name}:v{last.model_version.version} <FixtureBadge show={last.model_version.is_fixture} /></>],
              ["Policy generation / cohort", `${last.policy_generation} / ${last.cohort}`],
              ["Score", last.prediction ? `${fmt.num(last.prediction.score)} (threshold ${fmt.num(last.prediction.threshold)})` : "pending"],
              ["End-to-end", last.prediction ? fmt.ms(last.prediction.e2e_latency_ms) : "pending"],
              ["Trace", <code>{last.trace_id ?? "—"}</code>]]} />
            {last.warnings?.length > 0 && <ul className="warn">{last.warnings.map((w: any, i: number) => <li key={i}>{w.message} ({w.value})</li>)}</ul>}
          </div>
        )}
      </Card>
      <Card title="Recent receipts" right={<span className="muted small">refreshes every 2 s</span>}>
        {receipts.isLoading ? <Loading /> : receipts.error ? <ErrorBox error={receipts.error} /> : receipts.data.items.length === 0 ? <Empty>No events accepted yet.</Empty> : (
          <table>
            <thead><tr><th>Event</th><th>Device</th><th>Status</th><th>Model</th><th>Cohort</th><th>Score</th><th>End-to-end</th></tr></thead>
            <tbody>
              {receipts.data.items.map((r: any) => (
                <tr key={r.receipt_id} title={r.last_error ?? ""}>
                  <td><code>{fmt.short(r.event_id)}</code></td><td>{r.device_id}</td><td><Status value={r.status} /></td>
                  <td>{r.model_version.name}:v{r.model_version.version} <FixtureBadge show={r.model_version.is_fixture} /></td>
                  <td>{r.cohort}</td><td>{r.prediction ? fmt.num(r.prediction.score) : "—"}</td>
                  <td>{r.prediction ? fmt.ms(r.prediction.e2e_latency_ms) : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <p className="muted small">Latency uses server acceptance and scoring timestamps, never the simulated observed_at clock.</p>
      </Card>
      {canWrite && (
        <Card title="Bounded replay from a dataset">
          <form className="row" onSubmit={(e: FormEvent) => { e.preventDefault(); startReplay.mutate(); }}>
            <label>Start row <input type="number" value={replay.start_row} onChange={(e) => setReplay({ ...replay, start_row: +e.target.value })} /></label>
            <label>End row <input type="number" value={replay.end_row} onChange={(e) => setReplay({ ...replay, end_row: +e.target.value })} /></label>
            <label>Rate/s <input type="number" value={replay.rate_per_s} onChange={(e) => setReplay({ ...replay, rate_per_s: +e.target.value })} /></label>
            <button disabled={startReplay.isPending || !datasets.data?.items?.length}>Start replay</button>
          </form>
          <p className="muted small">Rows are transport fixtures with new event IDs and simulated timestamps; labels are posted after the replay as delayed outcomes.</p>
          <ErrorBox error={startReplay.error} />
          {startReplay.data && <Json value={startReplay.data} />}
        </Card>
      )}
    </div>
  );
}
