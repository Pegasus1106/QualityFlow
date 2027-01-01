"""Shared fixtures.

Database tests run against a real, freshly migrated PostgreSQL database (``qualityflow_test``)
using the real non-owner application roles, so RLS, grants, and constraints are exercised as
in production. Mock-only tests are never used to claim transaction, RLS, or Kafka correctness.
"""

from __future__ import annotations

import os
import tempfile
import uuid
from collections.abc import Iterator
from typing import Any

import pytest

PG_HOST = os.environ.get("QF_TEST_PG_HOST", "localhost")
PG_PORT = os.environ.get("QF_TEST_PG_PORT", "55432")
TEST_DB = os.environ.get("QF_TEST_DB", "qualityflow_test")
ADMIN_URL = os.environ.get(
    "QF_TEST_ADMIN_URL", f"postgresql+psycopg://postgres:postgres_local@{PG_HOST}:{PG_PORT}/postgres"
)
OWNER_URL = f"postgresql+psycopg://qf_owner:qf_owner_local@{PG_HOST}:{PG_PORT}/{TEST_DB}"
APP_URL = f"postgresql+psycopg://qf_app:qf_app_local@{PG_HOST}:{PG_PORT}/{TEST_DB}"
WORKER_URL = f"postgresql+psycopg://qf_worker:qf_worker_local@{PG_HOST}:{PG_PORT}/{TEST_DB}"

os.environ.setdefault("QF_ENV", "test")
os.environ["QF_DATABASE_URL"] = APP_URL
os.environ["QF_WORKER_DATABASE_URL"] = WORKER_URL
os.environ.setdefault("QF_ARTIFACT_ROOT", tempfile.mkdtemp(prefix="qf-artifacts-"))
os.environ.setdefault("QF_JWT_SECRET", "test-secret-0123456789abcdef0123456789abcdef")
os.environ["QF_PAID_LLM_ENABLED"] = "false"
os.environ.pop("QF_MLFLOW_TRACKING_URI", None)

PASSWORD = "test-password"


def _db_available() -> bool:
    from sqlalchemy import create_engine, text

    try:
        with create_engine(ADMIN_URL, connect_args={"connect_timeout": 2}).connect() as c:
            c.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001
        return False


@pytest.fixture(scope="session")
def migrated() -> Iterator[None]:
    if not _db_available():
        pytest.skip("PostgreSQL test server not reachable; run `make test-db` first")
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, text

    admin = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)"))
        c.execute(text(f"CREATE DATABASE {TEST_DB} OWNER qf_owner"))
    tdb_admin = create_engine(ADMIN_URL.rsplit("/", 1)[0] + f"/{TEST_DB}", isolation_level="AUTOCOMMIT")
    with tdb_admin.connect() as c:
        c.execute(text("REVOKE ALL ON SCHEMA public FROM PUBLIC"))
        c.execute(text("ALTER SCHEMA public OWNER TO qf_owner"))
        c.execute(text(f"GRANT CONNECT ON DATABASE {TEST_DB} TO qf_app, qf_worker"))
    tdb_admin.dispose()
    os.environ["QF_MIGRATION_DATABASE_URL"] = OWNER_URL
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cfg = Config(os.path.join(root, "db", "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(root, "db", "migrations"))
    command.upgrade(cfg, "head")
    yield
    admin.dispose()


@pytest.fixture(scope="session")
def owner_engine(migrated: None) -> Any:
    from sqlalchemy import create_engine

    return create_engine(OWNER_URL)


@pytest.fixture()
def app_engine(migrated: None) -> Any:
    from qf_core.db import get_engine

    return get_engine()


@pytest.fixture()
def worker_eng(migrated: None) -> Any:
    from qf_core.db import worker_engine

    return worker_engine()


def _truncate(owner_engine: Any) -> None:
    from sqlalchemy import text

    with owner_engine.begin() as c:
        c.execute(text("TRUNCATE tenants, users, dlq_records RESTART IDENTITY CASCADE"))


@pytest.fixture()
def world(owner_engine: Any, worker_eng: Any) -> dict[str, Any]:
    """Two tenants, each with viewer/engineer/admin users, a fixture champion model, and generation 0."""
    from demo.seed import seed_fixture_model_and_policy

    from qf_core.auth import hash_password
    from qf_worker.scoring import clear_cache

    _truncate(owner_engine)
    clear_cache()
    from sqlalchemy import text

    pw = hash_password(PASSWORD)
    out: dict[str, Any] = {"tenants": {}}
    with owner_engine.begin() as c:
        for slug in ("plant-a", "plant-b"):
            tid = uuid.uuid4()
            c.execute(
                text("INSERT INTO tenants (id, slug, name, is_demo) VALUES (:i, :s, :n, true)"),
                {"i": tid, "s": slug, "n": slug.upper()},
            )
            users = {}
            for role in ("viewer", "engineer", "admin"):
                uid = uuid.uuid4()
                uname = f"{slug.split('-')[1]}_{role}"
                c.execute(
                    text("INSERT INTO users (id, username, display_name, password_hash) VALUES (:i,:u,:d,:p)"),
                    {"i": uid, "u": uname, "d": uname, "p": pw},
                )
                c.execute(
                    text("INSERT INTO memberships (tenant_id, user_id, role) VALUES (:t,:u,:r)"),
                    {"t": tid, "u": uid, "r": role},
                )
                users[role] = {"id": uid, "username": uname}
            out["tenants"][slug] = {"id": tid, "users": users}
    for slug, t in out["tenants"].items():
        t["fixture_model_id"] = seed_fixture_model_and_policy(worker_eng, str(t["id"]))
    return out


@pytest.fixture()
def client(world: dict[str, Any]) -> Any:
    from fastapi.testclient import TestClient

    from qf_api.app import app

    return TestClient(app)


def login(client: Any, username: str) -> dict[str, str]:
    r = client.post("/api/v1/sessions", json={"username": username, "password": PASSWORD})
    assert r.status_code == 201, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def make_event(**over: Any) -> dict[str, Any]:
    ev = {
        "schema_version": 1,
        "event_id": str(uuid.uuid4()),
        "device_id": "sim-device-0001",
        "observed_at": "2027-01-01T10:00:00Z",
        "features": {
            "type": "M",
            "air_temperature_k": 298.1,
            "process_temperature_k": 308.6,
            "rotational_speed_rpm": 1551,
            "torque_nm": 42.8,
            "tool_wear_min": 0,
        },
    }
    feats = over.pop("features", None)
    ev.update(over)
    if feats:
        ev["features"].update(feats)
    return ev


def drain_direct(worker_eng: Any, max_rounds: int = 50) -> int:
    from qf_worker.relay import run_direct_once

    total = 0
    for _ in range(max_rounds):
        n = run_direct_once(worker_eng, "test-dispatcher")
        total += n
        if n == 0:
            break
    return total


def run_jobs(worker_eng: Any, kinds: list[str] | None = None, max_jobs: int = 20) -> int:
    from qf_worker.jobs_worker import run_once

    n = 0
    while n < max_jobs and run_once(worker_eng, "test-jobs", kinds):
        n += 1
    return n
