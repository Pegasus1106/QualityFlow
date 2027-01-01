import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, fmt } from "../api";
import { Badge, Card, Empty, ErrorBox, Loading, Status } from "../components/ui";

export default function Audit() {
  const [before, setBefore] = useState<number[]>([]);
  const cur = before[before.length - 1];
  const q = useQuery({ queryKey: ["audit", cur], queryFn: () => api(`/audit-events?limit=50${cur ? `&before_id=${cur}` : ""}`) });
  return (
    <Card title="Audit history">
      {q.isLoading ? <Loading /> : q.error ? <ErrorBox error={q.error} /> : q.data.items.length === 0 ? <Empty>No audit events.</Empty> : (
        <>
          <table>
            <thead><tr><th>#</th><th>When</th><th>Actor</th><th>Action</th><th>Target</th><th>Outcome</th><th>Details</th></tr></thead>
            <tbody>{q.data.items.map((a: any) => (
              <tr key={a.id}>
                <td>{a.id}</td><td>{fmt.time(a.created_at)}</td>
                <td>{a.actor ?? "—"} <Badge kind={a.actor_kind === "assistant" ? "fixture" : a.actor_kind === "system" ? "muted" : "info"}>{a.actor_kind}</Badge></td>
                <td>{a.action}</td><td className="small">{a.target_type} <code>{fmt.short(a.target_id)}</code></td><td><Status value={a.outcome} /></td>
                <td><code className="small">{JSON.stringify(a.details).slice(0, 140)}</code></td>
              </tr>
            ))}</tbody>
          </table>
          <div className="row">
            <button className="secondary" disabled={!before.length} onClick={() => setBefore(before.slice(0, -1))}>Newer</button>
            <button className="secondary" disabled={!q.data.next_before_id} onClick={() => setBefore([...before, q.data.next_before_id])}>Older</button>
          </div>
          <p className="muted small">{q.data.boundary}</p>
        </>
      )}
    </Card>
  );
}
