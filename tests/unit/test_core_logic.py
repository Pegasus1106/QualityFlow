from __future__ import annotations

from collections import Counter

import pytest
from hypothesis import given
from hypothesis import strategies as st

from qf_core import cohort
from qf_core.canonical import canonical_json, content_digest


def test_canonical_json_fixed_vector() -> None:
    assert canonical_json({"b": 1, "a": [1, 2, {"d": "é", "c": None}]}) == '{"a":[1,2,{"c":null,"d":"é"}],"b":1}'
    assert content_digest({"a": 1}) == "015abd7f5cc57a2dd94b7590f04ad8084273905ee33ec5cebeae62276a97f862"


@given(st.dictionaries(st.text(max_size=5), st.integers(), max_size=8))
def test_canonical_digest_is_key_order_independent(d: dict[str, int]) -> None:
    rev = dict(reversed(list(d.items())))
    assert content_digest(d) == content_digest(rev)


def test_canonical_rejects_nan() -> None:
    with pytest.raises(ValueError):
        canonical_json({"x": float("nan")})


def test_cohort_is_deterministic_and_stable() -> None:
    a = cohort.assign("t1", "sim-device-0001", "cand:x", 10, True)
    assert all(cohort.assign("t1", "sim-device-0001", "cand:x", 10, True) == a for _ in range(50))


def test_cohort_zero_percent_or_no_candidate_is_champion() -> None:
    assert cohort.assign("t", "d", "s", 0, True) == "champion"
    assert cohort.assign("t", "d", "s", 50, False) == "champion"


def test_cohort_share_near_target() -> None:
    c = Counter(cohort.assign("tenant", f"sim-device-{i:04d}", "cand:abc", 10, True) for i in range(5000))
    assert 0.08 < c["candidate"] / 5000 < 0.12


def test_canary_cohorts_nest_when_percent_grows() -> None:
    devs = [f"sim-device-{i:04d}" for i in range(2000)]
    at10 = {d for d in devs if cohort.assign("t", d, "cand:x", 10, True) == "candidate"}
    at25 = {d for d in devs if cohort.assign("t", d, "cand:x", 25, True) == "candidate"}
    assert at10 <= at25


def test_error_codes_map_to_statuses() -> None:
    from qf_core.errors import QFError

    assert QFError("IDEMPOTENCY_CONFLICT", "x").status == 409
    assert QFError("QUOTA_EXCEEDED", "x").status == 429
    assert QFError("BACKLOG_LIMIT", "x").status == 503
    with pytest.raises(ValueError):
        QFError("NOPE", "x")


def test_tokens_carry_no_role() -> None:
    import uuid

    from qf_core.auth import decode_token, issue_token

    tok, _ = issue_token(uuid.uuid4(), uuid.uuid4())
    claims = decode_token(tok)
    assert "role" not in claims and {"sub", "tid", "exp"} <= set(claims)


def test_budget_cost_rounding_is_conservative() -> None:
    from decimal import Decimal

    from qf_agent.budget import cost_usd

    assert cost_usd(1, 0, 0.25, 1.25) == Decimal("0.0001")
    assert cost_usd(900_000, 150_000, 1.0, 5.0) == Decimal("1.6500")


def test_committed_local_secrets_refused_outside_local() -> None:
    from qf_core.settings import Settings

    Settings(env="local")  # defaults are fine locally
    with pytest.raises(ValueError, match="refusing to start"):
        Settings(env="aws-demo")
    ok = Settings(
        env="demo",
        jwt_secret="x" * 40,
        database_url="postgresql+psycopg://qf_app:S3cret@db/q",
        worker_database_url="postgresql+psycopg://qf_worker:S3cret@db/q",
    )
    assert ok.env == "demo"
