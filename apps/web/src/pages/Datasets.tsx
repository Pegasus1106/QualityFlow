import { FormEvent, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Session, api, fmt } from "../api";
import { Card, Empty, ErrorBox, Json, KV, Loading, Status } from "../components/ui";

export default function Datasets({ session }: { session: Session }) {
  const qc = useQueryClient();
  const list = useQuery({
    queryKey: ["datasets"], queryFn: () => api("/datasets"),
    refetchInterval: (q) => (q.state.data?.items?.some((d: any) => ["queued", "validating"].includes(d.status)) ? 1500 : false),
  });
  const [file, setFile] = useState<File | null>(null);
  const [name, setName] = useState("AI4I 2020 (UCI, synthetic)");
  const [selected, setSelected] = useState<string | null>(null);
  const upload = useMutation({
    mutationFn: () => {
      const f = new FormData();
      f.append("file", file as File);
      f.append("name", name);
      f.append("source_url", "https://archive.ics.uci.edu/dataset/601/ai4i");
      return api("/datasets", { form: f });
    },
    onSuccess: (d) => { setSelected(d.id); qc.invalidateQueries({ queryKey: ["datasets"] }); },
  });
  const canWrite = session.tenant.role !== "viewer";
  const ds = list.data?.items?.find((d: any) => d.id === selected) ?? list.data?.items?.[0];

  return (
    <div className="grid two">
      <Card title="Datasets">
        {list.isLoading ? <Loading /> : list.error ? <ErrorBox error={list.error} /> : list.data.items.length === 0 ? (
          <Empty>No datasets yet. Upload the AI4I CSV (run <code>make fetch-data</code> to download and verify it).</Empty>
        ) : (
          <table>
            <thead><tr><th>Name</th><th>Status</th><th>Rows</th><th>SHA-256</th><th>Uploaded</th></tr></thead>
            <tbody>
              {list.data.items.map((d: any) => (
                <tr key={d.id} className={d.id === ds?.id ? "sel" : ""} onClick={() => setSelected(d.id)} tabIndex={0}
                    onKeyDown={(e) => e.key === "Enter" && setSelected(d.id)}>
                  <td>{d.name}</td><td><Status value={d.status} /></td><td>{d.row_count ?? "—"}</td>
                  <td><code>{d.content_sha256.slice(0, 12)}</code></td><td>{fmt.time(d.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {canWrite ? (
          <form className="inline" onSubmit={(e: FormEvent) => { e.preventDefault(); upload.mutate(); }}>
            <label>Name <input value={name} onChange={(e) => setName(e.target.value)} maxLength={120} /></label>
            <label>CSV (max 20 MiB) <input type="file" accept=".csv,text/csv" onChange={(e) => setFile(e.target.files?.[0] ?? null)} /></label>
            <button disabled={!file || upload.isPending}>{upload.isPending ? "Uploading…" : "Upload"}</button>
          </form>
        ) : <p className="muted">Viewers cannot upload datasets.</p>}
        <ErrorBox error={upload.error} />
      </Card>
      {ds && (
        <Card title={`Dataset: ${ds.name}`} right={<Status value={ds.status} />}>
          <KV items={[
            ["ID", <code>{ds.id}</code>], ["Content SHA-256", <code>{ds.content_sha256}</code>],
            ["Bytes", ds.byte_size], ["Parser", ds.parser_version],
            ["License", ds.manifest?.license?.name ?? "—"],
            ["Class counts", ds.manifest ? `${ds.manifest.class_counts.positive} positive / ${ds.manifest.class_counts.negative} negative` : "—"],
            ["Excluded columns", ds.manifest?.excluded_columns?.join(", ") ?? "—"],
          ]} />
          {ds.split_manifest && (
            <>
              <h3>Split ({ds.split_manifest.protocol})</h3>
              <table>
                <thead><tr><th>Split</th><th>Rows</th><th>Positive</th><th>Negative</th></tr></thead>
                <tbody>
                  {Object.entries(ds.split_manifest.counts).map(([k, v]: [string, any]) => (
                    <tr key={k}><td>{k}{k === "test" && " (locked)"}</td><td>{v.rows}</td><td>{v.positive}</td><td>{v.negative}</td></tr>
                  ))}
                </tbody>
              </table>
              <p className="muted small">Blocked source-order split: an operational exercise, not chronological field validation. Source row order is not a measured timestamp.</p>
            </>
          )}
          {ds.validation_errors && (
            <>
              <h3>Validation errors ({ds.validation_errors.error_count})</h3>
              <table>
                <thead><tr><th>Row</th><th>Column</th><th>Problem</th></tr></thead>
                <tbody>{ds.validation_errors.errors.map((e: any, i: number) => (
                  <tr key={i}><td>{e.row ?? "header"}</td><td>{e.column ?? "—"}</td><td>{e.message}</td></tr>
                ))}</tbody>
              </table>
            </>
          )}
          {ds.manifest?.license?.attribution && <p className="muted small">{ds.manifest.license.attribution}</p>}
          <details><summary>Manifest JSON</summary><Json value={ds.manifest} /></details>
        </Card>
      )}
    </div>
  );
}
