import { FormEvent, useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Session, api, fmt, newKey } from "../api";
import { Badge, Card, Empty, ErrorBox, FixtureBadge, KV, Loading, Status } from "../components/ui";

function ci(rep: any, k: string) {
  const c = rep?.ci95?.[k];
  return c ? `[${c[0].toFixed(3)}, ${c[1].toFixed(3)}]` : "n/a";
}

function Report({ title, ev, model }: { title: string; ev: any; model: any }) {
  if (!ev) return <Card title={title}><Empty>No validation evaluation (fixture models are not evaluated).</Empty></Card>;
  const r = ev.report;
  return (
    <Card title={`${title}: ${model.name}:v${model.version}`} right={<Status value={ev.verdict} />}>
      <KV items={[
        ["Split", `${r.split} — ${r.counts.rows} rows, ${r.counts.positive} positive, ${r.counts.negative} negative`],
        ["PR-AUC (primary)", `${fmt.num(r.pr_auc)} 95% CI ${ci(r, "pr_auc")}`],
        ["ROC-AUC", `${fmt.num(r.roc_auc)} 95% CI ${ci(r, "roc_auc")}`],
        ["Threshold (validation-selected)", fmt.num(r.threshold)],
        ["Precision / Recall / F1", `${fmt.num(r.precision)} / ${fmt.num(r.recall)} (CI ${ci(r, "recall")}) / ${fmt.num(r.f1)}`],
        ["Brier score", fmt.num(r.brier, 4)],
        ["Confusion (tn fp fn tp)", `${r.confusion.tn} ${r.confusion.fp} ${r.confusion.fn} ${r.confusion.tp}`],
        ["Serving (worker host)", r.serving ? `cold load ${r.serving.cold_load_ms} ms, single-row p95 ${r.serving.single_row_p95_ms} ms` : "—"],
        ["Artifact", <code>{model.artifact_sha256.slice(0, 16)}</code>],
        ["Code / seed", `${model.provenance?.code_version ?? "—"} / ${model.provenance?.seed ?? "—"}`],
      ]} />
      <h3>Gates</h3>
      <table><tbody>{ev.gates.map((g: any) => <tr key={g.gate}><td>{g.gate}</td><td><Status value={g.status} /></td><td className="small">{g.detail}</td></tr>)}</tbody></table>
      <h3>Segments</h3>
      <table>
        <thead><tr><th>Segment</th><th>Rows</th><th>Positive</th><th>PR-AUC</th><th>Recall</th><th>Warning</th></tr></thead>
        <tbody>{r.segments.map((s: any) => (
          <tr key={s.segment}><td>{s.segment}</td><td>{s.rows}</td><td>{s.positive}</td><td>{fmt.num(s.pr_auc)}</td><td>{fmt.num(s.recall)}</td><td className="warn small">{s.warning}</td></tr>
        ))}</tbody>
      </table>
      <h3>Calibration</h3>
      <div className="calib" role="img" aria-label="Calibration: mean predicted vs observed rate per bin">
        {r.calibration.map((b: any, i: number) => (
          <div key={i} title={`${b.count} rows, predicted ${b.mean_predicted.toFixed(3)}, observed ${b.observed_rate.toFixed(3)}`}>
            <span style={{ height: `${Math.max(2, b.mean_predicted * 100)}%` }} className="pred" />
            <span style={{ height: `${Math.max(2, b.observed_rate * 100)}%` }} className="obs" />
          </div>
        ))}
      </div>
      <p className="muted small">Left bar: mean predicted probability; right bar: observed failure rate; per 0.1 probability bin.</p>
      <details><summary>Limitations</summary><ul>{r.limitations.map((l: string, i: number) => <li key={i}>{l}</li>)}</ul></details>
    </Card>
  );
}

export default function Models({ session }: { session: Session }) {
  const qc = useQueryClient();
  const models = useQuery({ queryKey: ["models"], queryFn: () => api("/models") });
  const trained = (models.data?.items ?? []).filter((m: any) => !m.is_fixture);
  const [base, setBase] = useState("");
  const [cand, setCand] = useState("");
  useEffect(() => {
    if (!base && trained.length) setBase(trained.find((m: any) => m.algorithm === "logreg")?.id ?? trained[trained.length - 1].id);
    if (!cand && trained.length > 1) setCand(trained.find((m: any) => m.algorithm !== "logreg")?.id ?? trained[0].id);
  }, [trained.length]); // eslint-disable-line react-hooks/exhaustive-deps
  const cmp = useQuery({ queryKey: ["compare", base, cand], queryFn: () => api(`/comparisons?baseline=${base}&candidate=${cand}`), enabled: !!base && !!cand && base !== cand });
  const datasets = useQuery({ queryKey: ["datasets"], queryFn: () => api("/datasets") });
  const runs = useQuery({ queryKey: ["training-runs"], queryFn: () => api("/training-runs"),
    refetchInterval: (q) => (q.state.data?.items?.some((r: any) => ["queued", "running"].includes(r.status)) ? 2000 : false) });
  const [algo, setAlgo] = useState("hgb");
  const train = useMutation({
    mutationFn: () => api("/training-runs", { body: { dataset_id: datasets.data.items.find((d: any) => d.status === "valid").id, algorithm: algo, seed: 42 }, idempotencyKey: newKey("train") }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["training-runs"] }); qc.invalidateQueries({ queryKey: ["models"] }); },
  });
  const finalEval = useMutation({ mutationFn: (id: string) => api(`/models/${id}/final-evaluation`, { method: "POST" }), onSuccess: () => qc.invalidateQueries({ queryKey: ["models"] }) });

  if (models.isLoading) return <Loading />;
  if (models.error) return <ErrorBox error={models.error} />;
  return (
    <div className="grid">
      <Card title="Model versions">
        <table>
          <thead><tr><th>Model</th><th>Algorithm</th><th>Role</th><th>Validation verdict</th><th>Val PR-AUC</th><th>Val recall</th><th>MLflow</th><th>Locked test</th></tr></thead>
          <tbody>{models.data.items.map((m: any) => (
            <tr key={m.id}>
              <td>{m.name}:v{m.version} <FixtureBadge show={m.is_fixture} /></td><td>{m.algorithm}</td><td>{m.release_role ?? "—"}</td>
              <td>{m.verdict ? <Status value={m.verdict} /> : "—"}</td><td>{fmt.num(m.val_pr_auc)}</td><td>{fmt.num(m.val_recall)}</td>
              <td className="small">{m.mlflow_model_name ? `${m.mlflow_model_name} v${m.mlflow_model_version}` : "—"}</td>
              <td>{m.is_fixture ? "—" : m.final_test_evaluation_id ? <Badge kind="info">evaluated once</Badge> :
                session.tenant.role === "admin" ? <button className="secondary small" onClick={() => window.confirm("Evaluate the locked test split? This can be done once per version; further model iteration must not use it.") && finalEval.mutate(m.id)}>Evaluate locked test</button> : "not run"}</td>
            </tr>
          ))}</tbody>
        </table>
        <ErrorBox error={finalEval.error} />
        {session.tenant.role !== "viewer" && (
          <form className="inline" onSubmit={(e: FormEvent) => { e.preventDefault(); train.mutate(); }}>
            <label>Train <select value={algo} onChange={(e) => setAlgo(e.target.value)}><option value="logreg">logistic regression</option><option value="hgb">hist gradient boosting</option><option value="rf">random forest</option></select></label>
            <button disabled={train.isPending || !datasets.data?.items?.some((d: any) => d.status === "valid")}>Start bounded training job</button>
            <span className="muted small">{runs.data?.items?.filter((r: any) => ["queued", "running"].includes(r.status)).length ? "training in progress…" : ""}</span>
          </form>
        )}
        <ErrorBox error={train.error} />
      </Card>
      {trained.length < 2 ? <Card title="Comparison"><Empty>Train at least two models to compare them.</Empty></Card> : (
        <>
          <Card title="Compare (validation split only)">
            <div className="row">
              <label>Baseline <select value={base} onChange={(e) => setBase(e.target.value)}>{trained.map((m: any) => <option key={m.id} value={m.id}>{m.name}:v{m.version}</option>)}</select></label>
              <label>Candidate <select value={cand} onChange={(e) => setCand(e.target.value)}>{trained.map((m: any) => <option key={m.id} value={m.id}>{m.name}:v{m.version}</option>)}</select></label>
            </div>
            {cmp.data?.note && <p className="warn">{cmp.data.note}</p>}
            <p className="muted small">Locked test results are not shown here; they are evaluated once per version under the recorded protocol. A candidate is allowed to lose.</p>
          </Card>
          {cmp.isLoading ? <Loading /> : cmp.error ? <ErrorBox error={cmp.error} /> : cmp.data && (
            <div className="grid two">
              <Report title="Baseline" ev={cmp.data.baseline.evaluation} model={cmp.data.baseline.model} />
              <Report title="Candidate" ev={cmp.data.candidate.evaluation} model={cmp.data.candidate.model} />
            </div>
          )}
        </>
      )}
    </div>
  );
}
