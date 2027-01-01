"""Seed the named demo environment.

    python -m demo.seed                     # tenants, users, fixture model, generation 0
    python -m demo.seed --with-data         # + import AI4I, train logreg and hgb (real job code path)

Identity rows (tenants/users/memberships) are written with the owner role because the
application roles can only read them. Everything else goes through the worker role under
tenant context, i.e. through RLS, exactly as the running system does.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, text

from qf_core.artifacts import get_store, model_key
from qf_core.auth import hash_password
from qf_core.canonical import file_sha256
from qf_core.db import one, tenant_tx, worker_engine
from qf_core.releases import write_generation
from qf_ml.models import FIXTURE_SPEC, write_fixture

DEMO_TENANTS = [("demo-plant", "Demo Plant (simulated)"), ("other-plant", "Other Plant (isolation check)")]
DEMO_USERS = [  # (username, display name, {tenant_slug: role})
    ("admin", "Demo Admin", {"demo-plant": "admin"}),
    ("engineer", "Demo Engineer", {"demo-plant": "engineer"}),
    ("viewer", "Demo Viewer", {"demo-plant": "viewer"}),
    ("other_engineer", "Other Plant Engineer", {"other-plant": "engineer"}),
]


def seed_fixture_model_and_policy(engine: Engine, tenant_id: str) -> str:
    """Create fixture:v1 (deterministic, clearly marked) and release generation 0 if absent."""
    store = get_store()
    with tenant_tx(engine, tenant_id) as conn:
        existing = one(conn, "SELECT id FROM model_versions WHERE name = 'fixture' AND version = 1")
        if existing:
            return str(existing["id"])
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "fixture.json")
        write_fixture(path)
        sha = file_sha256(path)
        uri = store.put_file(path, model_key(tenant_id, "fixture", 1, sha, "json"))
    with tenant_tx(engine, tenant_id) as conn:
        mv = one(
            conn,
            """INSERT INTO model_versions (tenant_id, name, version, algorithm, is_fixture, artifact_uri,
                              artifact_sha256, threshold, feature_schema, params, provenance)
                          VALUES (:t, 'fixture', 1, 'fixture', true, :u, :h, 0.5, CAST(:fs AS jsonb), '{}'::jsonb,
                                  CAST(:pr AS jsonb)) RETURNING id""",
            {
                "t": tenant_id,
                "u": uri,
                "h": sha,
                "fs": json.dumps({"allowlist": [*list(FIXTURE_SPEC["terms"]), "type"], "training_ranges": None}),
                "pr": json.dumps({"note": FIXTURE_SPEC["note"]}),
            },
        )
        assert mv is not None
        head = one(conn, "SELECT generation FROM release_heads WHERE tenant_id = :t", {"t": tenant_id})
        if head is None:
            write_generation(
                conn,
                tenant_id,
                champion=str(mv["id"]),
                candidate=None,
                pct=0,
                action_id=None,
                evaluation_id=None,
                expected_generation=None,
            )
        conn.execute(
            text(
                "INSERT INTO processing_runs (tenant_id, kind, purpose) VALUES (:t, 'canonical',"
                " 'canonical ingestion') ON CONFLICT DO NOTHING"
            ),
            {"t": tenant_id},
        )
    return str(mv["id"])


def seed_identities(owner: Engine, password: str) -> dict[str, str]:
    pw = hash_password(password)
    ids: dict[str, str] = {}
    with owner.begin() as c:
        for slug, name in DEMO_TENANTS:
            c.execute(
                text("INSERT INTO tenants (slug, name, is_demo) VALUES (:s, :n, true) ON CONFLICT (slug) DO NOTHING"),
                {"s": slug, "n": name},
            )
            ids[slug] = str(c.execute(text("SELECT id FROM tenants WHERE slug = :s"), {"s": slug}).scalar_one())
        for uname, disp, roles in DEMO_USERS:
            c.execute(
                text(
                    "INSERT INTO users (username, display_name, password_hash) VALUES (:u, :d, :p)"
                    " ON CONFLICT (username) DO UPDATE SET password_hash = EXCLUDED.password_hash"
                ),
                {"u": uname, "d": disp, "p": pw},
            )
            uid = c.execute(text("SELECT id FROM users WHERE username = :u"), {"u": uname}).scalar_one()
            for slug, role in roles.items():
                c.execute(
                    text(
                        "INSERT INTO memberships (tenant_id, user_id, role) VALUES (:t, :u, :r)"
                        " ON CONFLICT (tenant_id, user_id) DO UPDATE SET role = EXCLUDED.role"
                    ),
                    {"t": ids[slug], "u": uid, "r": role},
                )
    return ids


def import_and_train(engine: Engine, tenant_id: str, csv_path: Path, admin_user: str) -> dict[str, Any]:
    """Upload AI4I through the dataset/job code path and train the baseline and candidate models."""
    from qf_core.canonical import sha256_hex
    from qf_core.jobs import enqueue
    from qf_ml.data import PARSER_VERSION
    from qf_worker.jobs_worker import run_once

    raw = csv_path.read_bytes()
    sha = sha256_hex(raw)
    with tenant_tx(engine, tenant_id) as conn:
        ds = one(conn, "SELECT id, status FROM datasets WHERE content_sha256 = :h", {"h": sha})
        if ds is None:
            ds = one(
                conn,
                """INSERT INTO datasets (tenant_id, name, status, content_sha256, byte_size, parser_version,
                                  source, raw_csv, created_by) VALUES (:t, 'AI4I 2020 (UCI, synthetic)', 'queued', :h,
                                  :s, :pv, CAST(:src AS jsonb), :raw, :u) RETURNING id, status""",
                {
                    "t": tenant_id,
                    "h": sha,
                    "s": len(raw),
                    "pv": PARSER_VERSION,
                    "raw": raw,
                    "u": admin_user,
                    "src": json.dumps(
                        {"source_url": "https://archive.ics.uci.edu/dataset/601/ai4i", "filename": "ai4i2020.csv"}
                    ),
                },
            )
            enqueue(
                conn,
                tenant_id=tenant_id,
                kind="dataset_validate",
                payload={"dataset_id": str(ds["id"])},
                created_by=admin_user,
            )
    while run_once(engine, "seed", ["dataset_validate"]):
        pass
    out: dict[str, Any] = {"dataset_id": str(ds["id"])}
    for algo in ("logreg", "hgb"):
        with tenant_tx(engine, tenant_id) as conn:
            have = one(conn, "SELECT id FROM model_versions WHERE name = :n", {"n": algo})
            if have:
                out[algo] = str(have["id"])
                continue
            enqueue(
                conn,
                tenant_id=tenant_id,
                kind="train",
                created_by=admin_user,
                max_attempts=2,
                payload={
                    "dataset_id": str(ds["id"]),
                    "algorithm": algo,
                    "seed": 42,
                    "max_candidates": 4,
                    "model_name": algo,
                },
            )
        while run_once(engine, "seed", ["train"]):
            pass
        with tenant_tx(engine, tenant_id) as conn:
            mv = one(conn, "SELECT id FROM model_versions WHERE name = :n ORDER BY version DESC LIMIT 1", {"n": algo})
            out[algo] = str(mv["id"]) if mv else None
    return out


def promote_baseline(engine: Engine, tenant_id: str, logreg_id: str) -> None:
    """Make the trained baseline the champion in generation 1 (seed-time bootstrap, audited)."""
    from qf_core import audit

    with tenant_tx(engine, tenant_id) as conn:
        pol = one(
            conn,
            "SELECT p.generation, p.champion_version_id FROM release_heads h"
            " JOIN release_policies p ON p.id = h.policy_id",
        )
        if pol and str(pol["champion_version_id"]) == logreg_id:
            return
        ev = one(
            conn,
            "SELECT id FROM evaluations WHERE model_version_id = CAST(:m AS uuid) AND kind = 'validation'"
            " ORDER BY created_at DESC LIMIT 1",
            {"m": logreg_id},
        )
        newp = write_generation(
            conn,
            tenant_id,
            champion=logreg_id,
            candidate=None,
            pct=0,
            action_id=None,
            evaluation_id=str(ev["id"]) if ev else None,
            expected_generation=pol["generation"] if pol else None,
        )
        audit.record(
            conn,
            tenant_id=tenant_id,
            actor_kind="system",
            action="seed.baseline_champion",
            target_type="release_policy",
            target_id=newp["id"],
            details={"generation": newp["generation"], "note": "seed bootstrap, not an approved action"},
        )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--with-data", action="store_true", help="import AI4I and train two models")
    ap.add_argument("--csv", default="data/raw/ai4i2020.csv")
    args = ap.parse_args(argv)
    owner_url = os.environ.get("QF_MIGRATION_DATABASE_URL")
    if not owner_url:
        print("QF_MIGRATION_DATABASE_URL (owner role) is required", file=sys.stderr)
        return 2
    password = os.environ.get("QF_DEMO_PASSWORD", "demo-password")
    ids = seed_identities(create_engine(owner_url), password)
    eng = worker_engine()
    for slug, tid in ids.items():
        seed_fixture_model_and_policy(eng, tid)
        with tenant_tx(eng, tid) as conn:
            conn.execute(
                text(
                    "INSERT INTO llm_budgets (tenant_id, period, limit_usd) VALUES (:t, to_char(now(), 'YYYY-MM'),"
                    " :l) ON CONFLICT DO NOTHING"
                ),
                {"t": tid, "l": float(os.environ.get("QF_LLM_MONTHLY_LIMIT_USD", "5"))},
            )
        print(f"seeded tenant {slug} ({tid})")
    if args.with_data:
        csv = Path(args.csv)
        if not csv.exists():
            print(f"{csv} not found; run `python -m demo.fetch_ai4i` first", file=sys.stderr)
            return 2
        with create_engine(owner_url).connect() as c:
            admin_id = str(c.execute(text("SELECT id FROM users WHERE username = 'admin'")).scalar_one())
        res = import_and_train(eng, ids["demo-plant"], csv, admin_id)
        if res.get("logreg"):
            promote_baseline(eng, ids["demo-plant"], res["logreg"])
        print(json.dumps(res, indent=2))
    print(
        f"demo users: admin / engineer / viewer / other_engineer (password from QF_DEMO_PASSWORD; default "
        f"'{'demo-password' if 'QF_DEMO_PASSWORD' not in os.environ else '***'}')"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
