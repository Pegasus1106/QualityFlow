# Demo script (5–7 minutes) and workshops

Start from a clean, seeded state: `make dev-streaming && make seed-demo` (or `make demo-reset CONFIRM=demo-plant`).
The scripted rehearsal `python -m demo.walkthrough` performs the same steps through the API and writes
`docs/evidence/walkthrough-latest.json`; on the reference laptop it completes in about 30 seconds.

| Time | In the UI | Point to make |
| --- | --- | --- |
| 0:00–0:45 | Overview: SIMULATED DATA badge, policy generation, backlog, label coverage | Scope and who the user is |
| 0:45–1:30 | Live workflow: submit one event, open the receipt; start a 500-row replay | 202 only after commit; pinned model/generation/cohort; trace ID |
| 1:30–2:30 | Models: compare `logreg:v1` vs `hgb:v1` | Counts, CIs, segments (H has 2 positives), baseline `inconclusive` and why |
| 2:30–3:15 | Releases: propose `hgb:v1` at 10% (engineer), approve exact digest, execute (admin) | Digest binding, generation CAS; re-execute returns the existing result |
| 3:15–4:15 | Releases → Demo fault injection on the candidate (700 ms, 30% errors) | Labeled DEMO FAULT; Overview shows candidate errors |
| 4:15–5:15 | Incidents: detector-opened incident → Request bounded investigation | FIXTURE badge, cited evidence IDs, flagged injection text, missing labels called out |
| 5:15–6:15 | Releases: submit the assistant's draft, approve, execute; try the stale competing proposal | Stale approval rejected; new events route to the champion; old assignments unchanged; Audit page |
| 6:15–7:00 | `docs/evidence/README.md`: tests, drills, benchmark, restore; AWS not yet run | Measured limits and what remains |

Fallback if something breaks live: the walkthrough JSON and the test reports are the recording; a broken state is shown
as broken (`intervention_required`, `unknown`), never repaired with hidden SQL.

## Workshop A: ingestion and data quality

1. On Live workflow, submit a valid event. Then resubmit it unchanged (original receipt) and with changed torque (409).
2. Add `{"machine_failure": 1}` in "Extra feature keys" (422 naming the key). Set Type to `X` (422). Clear torque (422).
3. On Datasets, upload a CSV with an extra column: the validation job marks it `invalid` and lists the column.
4. Find the rule: `packages/contracts/schemas/reading_event.v1.json` and `qf_ml/data.py`.

Success: one corrected event with one stored prediction, and an explanation for every rejection.

## Workshop B: model comparison

1. On Datasets, read the split counts. Why does the test split say "locked"?
2. On Models, train `rf` (bounded search, one job at a time). Compare it with `logreg:v1` and `hgb:v1`.
3. Decide for each candidate whether the gates pass, fail, or are inconclusive, and whether the confidence intervals
   support the claim. A candidate is allowed to lose.

Success: you can say when the data cannot support a strong conclusion (for example, anything about type H).

## Workshop C: incident and rollback

1. Start a 10% canary, inject a demo fault, wait for the incident (about 20–30 s with steady traffic).
2. Request an investigation. Check every observation's evidence ID against the Evidence panel.
3. Try to execute the assistant's draft before submitting it (409). Submit, approve, execute.
4. Execute an older approved proposal against the new generation (409 `STALE_APPROVAL`).
5. On Audit, reconstruct who proposed, approved, executed, and what was rejected.

Success: a rejected unsafe action and a complete audit trail.
