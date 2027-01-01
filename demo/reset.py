"""Demo reset: deletes one demo tenant's application data, then re-seeds it.

    python -m demo.reset --tenant demo-plant --confirm-demo-reset demo-plant

Refuses unless QF_ENV is local/demo, the tenant is flagged is_demo, and the confirmation flag
repeats the tenant slug exactly. It prints what will be removed before deleting. It never
touches AWS buckets, Terraform state, backups, or evidence files. Stop writers (replays,
workers) first; `make demo-reset` does this.
"""

from __future__ import annotations

import argparse
import os
import sys

from sqlalchemy import create_engine, text

TABLES = [  # child -> parent order; all filtered by tenant_id
    "predictions",
    "scoring_errors",
    "labels",
    "processing_assignments",
    "outbox",
    "ingest_events",
    "action_attempts",
    "actions",
    "approvals",
    "action_proposals",
    "investigations",
    "incidents",
    "llm_reservations",
    "llm_budgets",
    "demo_faults",
    "evaluations",
    "release_heads",
    "release_policies",
    "processing_runs",
    "model_versions",
    "split_manifests",
    "dataset_labels",
    "dataset_rows",
    "datasets",
    "jobs",
    "idempotency_keys",
    "audit_events",
]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tenant", required=True)
    ap.add_argument("--confirm-demo-reset", default="")
    ap.add_argument("--with-data", action="store_true")
    args = ap.parse_args(argv)
    env = os.environ.get("QF_ENV", "local")
    if env not in ("local", "demo"):
        print(f"refusing: QF_ENV={env} is not a demo environment", file=sys.stderr)
        return 2
    if args.confirm_demo_reset != args.tenant:
        print("refusing: pass --confirm-demo-reset <same tenant slug>", file=sys.stderr)
        return 2
    url = os.environ.get("QF_RESET_DATABASE_URL")  # superuser/operator URL; owner is subject to FORCE RLS
    if not url:
        print("QF_RESET_DATABASE_URL (operator role) is required", file=sys.stderr)
        return 2
    eng = create_engine(url)
    with eng.begin() as c:
        t = c.execute(text("SELECT id, is_demo FROM tenants WHERE slug = :s"), {"s": args.tenant}).first()
        if t is None or not t.is_demo:
            print(f"refusing: tenant {args.tenant} does not exist or is not a demo tenant", file=sys.stderr)
            return 2
        counts = {
            tb: c.execute(text(f"SELECT count(*) FROM {tb} WHERE tenant_id = :t"), {"t": t.id}).scalar()
            for tb in TABLES
        }
        print(f"will remove from tenant {args.tenant} ({t.id}):")
        for tb, n in counts.items():
            if n:
                print(f"  {tb}: {n}")
        c.execute(text("DELETE FROM dlq_records WHERE tenant_id = :t"), {"t": t.id})
        for tb in TABLES:
            c.execute(text(f"DELETE FROM {tb} WHERE tenant_id = :t"), {"t": t.id})
    print("deleted; re-seeding from versioned manifests")
    from demo import seed

    return seed.main(["--with-data"] if args.with_data else [])


if __name__ == "__main__":
    raise SystemExit(main())
