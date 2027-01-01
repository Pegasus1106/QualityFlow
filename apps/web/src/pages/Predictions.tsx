import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, fmt } from "../api";
import { Badge, Card, Empty, ErrorBox, FixtureBadge, Loading } from "../components/ui";

export default function Predictions() {
  const [cursors, setCursors] = useState<string[]>([]);
  const [device, setDevice] = useState("");
  const cursor = cursors[cursors.length - 1];
  const params = new URLSearchParams({ limit: "50" });
  if (cursor) params.set("cursor", cursor);
  if (device) params.set("device_id", device);
  const q = useQuery({ queryKey: ["predictions", cursor, device], queryFn: () => api(`/predictions?${params}`), refetchInterval: cursor ? false : 4000 });
  return (
    <Card title="Prediction history" right={
      <label className="inline">Device <input value={device} placeholder="sim-device-0001" onChange={(e) => { setDevice(e.target.value); setCursors([]); }} /></label>}>
      {q.isLoading ? <Loading /> : q.error ? <ErrorBox error={q.error} /> : q.data.items.length === 0 ? <Empty>No predictions.</Empty> : (
        <>
          <table>
            <thead><tr><th>Scored</th><th>Event</th><th>Device</th><th>Model</th><th>Run</th><th>Gen</th><th>Cohort</th><th>Score</th><th>Threshold</th><th>Predicted</th><th>Label</th><th>E2E</th></tr></thead>
            <tbody>
              {q.data.items.map((p: any) => (
                <tr key={p.id}>
                  <td>{fmt.time(p.scored_at)}</td><td><code title={p.trace_id}>{fmt.short(p.event_id)}</code></td><td>{p.device_id}</td>
                  <td>{p.model_name}:v{p.model_version} <FixtureBadge show={p.is_fixture} />{p.fault_injected && <Badge kind="bad">demo fault</Badge>}</td>
                  <td>{p.run_kind}</td><td>{p.policy_generation}</td><td>{p.cohort}</td><td>{fmt.num(p.score)}</td><td>{fmt.num(p.threshold)}</td>
                  <td>{p.predicted_label ? "failure" : "ok"}</td><td>{p.label === null ? <span className="muted">not arrived</span> : p.label ? "failure" : "ok"}</td>
                  <td>{fmt.ms(p.e2e_latency_ms)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="row">
            <button className="secondary" disabled={!cursors.length} onClick={() => setCursors(cursors.slice(0, -1))}>Newer</button>
            <button className="secondary" disabled={!q.data.next_cursor} onClick={() => setCursors([...cursors, q.data.next_cursor])}>Older</button>
          </div>
        </>
      )}
    </Card>
  );
}
