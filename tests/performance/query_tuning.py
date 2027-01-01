"""Measured query tuning on a DISPOSABLE database (doc 02 §4, doc 05 §4).

Target: the operator list "accepted events that need intervention" (GET /receipts?status=failed),
run under the real application role with tenant context, against a seeded tenant distribution.
Compares plans/timings before and after a partial index, and reports index size and write overhead.
EXPLAIN ANALYZE executes the statement, so only read queries are analysed here.

    docker run --rm --network qualityflow_default -v $PWD:/app -w /app qualityflow/python:dev \
        python -m tests.performance.query_tuning
"""

from __future__ import annotations

import json
import os
import time

from sqlalchemy import create_engine, text

HOST = os.environ.get("QF_TEST_PG_HOST", "postgres")
ADMIN = f"postgresql+psycopg://postgres:postgres_local@{HOST}:5432"
DB = "qualityflow_tuning"
EVENTS_PER_TENANT = int(os.environ.get("QF_TUNING_EVENTS", "200000"))
TENANTS = 4
FAILED_RATE = 0.002

QUERY_BEFORE = """
SELECT e.event_id FROM ingest_events e
JOIN processing_assignments a ON a.event_id = e.event_id AND a.tenant_id = e.tenant_id
JOIN processing_runs r ON r.id = a.processing_run_id AND r.kind = 'canonical'
WHERE a.status = 'failed' ORDER BY e.accepted_at DESC LIMIT 25"""

# Same result set: assignment.created_at is written in the acceptance transaction right after accepted_at.
QUERY_AFTER = """
SELECT a.event_id FROM processing_assignments a
JOIN processing_runs r ON r.id = a.processing_run_id AND r.kind = 'canonical'
WHERE a.status = 'failed' ORDER BY a.created_at DESC LIMIT 25"""

INDEX = (
    "CREATE INDEX assignments_failed_recent ON processing_assignments (tenant_id, created_at DESC) "
    "WHERE status = 'failed'"
)


def explain(eng, tenant: str, sql: str) -> dict:  # type: ignore[no-untyped-def]
    with eng.begin() as c:
        c.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant})
        for _ in range(3):  # warm cache
            c.execute(text(sql)).all()
        plan = c.execute(text(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {sql}")).scalar()
        timings = []
        for _ in range(20):
            t0 = time.perf_counter()
            c.execute(text(sql)).all()
            timings.append((time.perf_counter() - t0) * 1000)
    p = plan[0]
    timings.sort()
    return {
        "execution_ms": p["Execution Time"],
        "planning_ms": p["Planning Time"],
        "shared_hit_blocks": p["Plan"].get("Shared Hit Blocks"),
        "shared_read_blocks": p["Plan"].get("Shared Read Blocks"),
        "top_node": p["Plan"]["Node Type"],
        "client_p50_ms": round(timings[10], 3),
        "client_p95_ms": round(timings[18], 3),
        "plan_text": plan,
    }


def insert_overhead(admin_db, tenant: str, run: str, n: int = 20000) -> float:  # type: ignore[no-untyped-def]
    with admin_db.begin() as c:
        t0 = time.perf_counter()
        c.execute(
            text(f"""
            WITH ev AS (INSERT INTO ingest_events (tenant_id, event_id, device_id, observed_at, schema_version, features, payload_hash)
                        SELECT :t, gen_random_uuid(), 'sim-device-0001', now(), 1, '{{}}'::jsonb, repeat('a', 64)
                        FROM generate_series(1, {n}) RETURNING event_id)
            INSERT INTO processing_assignments (tenant_id, processing_run_id, event_id, model_version_id, policy_generation, cohort, status)
            SELECT :t, :r, event_id, (SELECT id FROM model_versions WHERE tenant_id = :t LIMIT 1), 0, 'champion',
                   CASE WHEN random() < {FAILED_RATE} THEN 'failed' ELSE 'processed' END FROM ev"""),
            {"t": tenant, "r": run},
        )
        dt = time.perf_counter() - t0
        c.execute(text("ROLLBACK"))
    return round(dt * 1000 / n * 1000, 2)  # microseconds per event+assignment


def main() -> int:
    admin = create_engine(f"{ADMIN}/postgres", isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)"))
        c.execute(text(f"CREATE DATABASE {DB} OWNER qf_owner"))
    sup = create_engine(f"{ADMIN}/{DB}")
    with sup.begin() as c:
        c.execute(text("REVOKE ALL ON SCHEMA public FROM PUBLIC; ALTER SCHEMA public OWNER TO qf_owner"))
        c.execute(text(f"GRANT CONNECT ON DATABASE {DB} TO qf_app, qf_worker"))
    os.environ["QF_MIGRATION_DATABASE_URL"] = f"postgresql+psycopg://qf_owner:qf_owner_local@{HOST}:5432/{DB}"
    from alembic import command
    from alembic.config import Config

    cfg = Config("db/alembic.ini")
    cfg.set_main_option("script_location", "db/migrations")
    command.upgrade(cfg, "0001")
    t_seed = time.perf_counter()
    tenants = []
    with sup.begin() as c:
        for i in range(TENANTS):
            tid = c.execute(
                text("INSERT INTO tenants (slug, name) VALUES (:s, :s) RETURNING id"), {"s": f"tune-{i}"}
            ).scalar()
            mv = c.execute(
                text("""INSERT INTO model_versions (tenant_id, name, version, algorithm, artifact_uri, artifact_sha256,
                                   threshold, feature_schema) VALUES (:t, 'm', 1, 'fixture', 'local://x', repeat('a', 64), 0.5,
                                   '{}'::jsonb) RETURNING id"""),
                {"t": tid},
            ).scalar()
            run = c.execute(
                text(
                    "INSERT INTO processing_runs (tenant_id, kind, purpose) VALUES (:t, 'canonical', 'c') RETURNING id"
                ),
                {"t": tid},
            ).scalar()
            n = EVENTS_PER_TENANT * (i + 1) // 2  # uneven tenant sizes
            c.execute(
                text(f"""
                WITH ev AS (INSERT INTO ingest_events (tenant_id, event_id, device_id, observed_at, schema_version, features,
                                                       payload_hash, accepted_at)
                            SELECT :t, gen_random_uuid(), 'sim-device-' || lpad((g % 50)::text, 4, '0'), now(), 1,
                                   '{{}}'::jsonb, repeat('a', 64), now() - make_interval(secs => g)
                            FROM generate_series(1, {n}) g RETURNING event_id, accepted_at)
                INSERT INTO processing_assignments (tenant_id, processing_run_id, event_id, model_version_id, policy_generation,
                                                    cohort, status, created_at)
                SELECT :t, :r, event_id, :m, 0, 'champion',
                       CASE WHEN random() < {FAILED_RATE} THEN 'failed' ELSE 'processed' END, accepted_at FROM ev"""),
                {"t": tid, "r": run, "m": mv},
            )
            tenants.append((str(tid), str(run), n))
        c.execute(text("ANALYZE"))
    seed_s = time.perf_counter() - t_seed
    app = create_engine(f"postgresql+psycopg://qf_app:qf_app_local@{HOST}:5432/{DB}")
    target, run, n = tenants[-1]
    before = explain(app, target, QUERY_BEFORE)
    ins_before = insert_overhead(sup, target, run)
    with sup.begin() as c:
        c.execute(text(INDEX))
        c.execute(text("ANALYZE processing_assignments"))
        size = c.execute(text("SELECT pg_relation_size('assignments_failed_recent')")).scalar()
        total_idx = c.execute(text("SELECT pg_indexes_size('processing_assignments')")).scalar()
    after_same_query = explain(app, target, QUERY_BEFORE)
    after = explain(app, target, QUERY_AFTER)
    ins_after = insert_overhead(sup, target, run)
    with app.begin() as c:
        c.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": target})
        same = [r[0] for r in c.execute(text(QUERY_BEFORE)).all()] == [r[0] for r in c.execute(text(QUERY_AFTER)).all()]
    report = {
        "measured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "database": "disposable qualityflow_tuning (dropped afterwards)",
        "seed": {
            "tenants": [{"events": t[2]} for t in tenants],
            "failed_rate": FAILED_RATE,
            "seed_seconds": round(seed_s, 1),
        },
        "target_tenant_events": n,
        "role": "qf_app with RLS tenant context",
        "query": "accepted events needing intervention, newest 25 (GET /receipts?status=failed)",
        "before": {k: v for k, v in before.items() if k != "plan_text"},
        "after_index_original_query": {k: v for k, v in after_same_query.items() if k != "plan_text"},
        "after_index_rewritten_query": {k: v for k, v in after.items() if k != "plan_text"},
        "same_results": same,
        "index": {"ddl": INDEX, "bytes": size, "table_total_index_bytes_after": total_idx},
        "write_overhead_us_per_event_assignment": {"before": ins_before, "after": ins_after},
        "plans": {"before": before["plan_text"], "after": after["plan_text"]},
    }
    os.makedirs("docs/evidence", exist_ok=True)
    with open("docs/evidence/query-tuning-latest.json", "w") as fh:
        json.dump(report, fh, indent=2, default=str)
    print(json.dumps({k: v for k, v in report.items() if k != "plans"}, indent=2, default=str))
    with admin.connect() as c:
        c.execute(text(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
