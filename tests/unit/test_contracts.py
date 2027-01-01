from __future__ import annotations

import json
from pathlib import Path

import pytest

from qf_contracts import MAX_EVENT_BYTES, ContractError, load_schema, parse_json_strict, validate, validate_event

EX = Path(__file__).resolve().parents[2] / "packages" / "contracts" / "examples"


@pytest.mark.parametrize("path", sorted((EX / "valid").glob("*.json")), ids=lambda p: p.stem)
def test_valid_examples_pass(path: Path) -> None:
    validate_event(json.loads(path.read_text()))


@pytest.mark.parametrize("path", sorted((EX / "invalid").glob("*.json")), ids=lambda p: p.stem)
def test_invalid_examples_fail(path: Path) -> None:
    with pytest.raises(ContractError):
        validate_event(json.loads(path.read_text()))


def test_nan_is_rejected_at_parse_time() -> None:
    raw = (EX / "invalid" / "nan_torque.json.txt").read_bytes()
    with pytest.raises(ContractError, match="non-finite"):
        parse_json_strict(raw)


def test_python_infinity_rejected_by_validator() -> None:
    doc = json.loads((EX / "valid" / "event_basic.json").read_text())
    doc["features"]["torque_nm"] = float("inf")
    with pytest.raises(ContractError):
        validate_event(doc)


def test_oversize_payload_rejected() -> None:
    with pytest.raises(ContractError, match="exceeds"):
        parse_json_strict(b" " * (MAX_EVENT_BYTES + 1))


def test_server_authoritative_fields_not_accepted() -> None:
    props = load_schema("reading_event.v1")["properties"]
    for field in (
        "tenant_id",
        "accepted_at",
        "model_version",
        "processing_run_id",
        "policy_generation",
        "payload_hash",
        "machine_failure",
    ):
        assert field not in props
    assert load_schema("reading_event.v1")["additionalProperties"] is False


def test_all_schemas_are_valid_draft_2020_12() -> None:
    for name in ("reading_event.v1", "error.v1", "scoring_envelope.v1", "release_action.v1"):
        load_schema(name)


def test_error_contract_accepts_typed_body() -> None:
    from qf_core.errors import QFError

    body = QFError("BACKLOG_LIMIT", "stop", retry_after_s=30).body("req-1")
    validate("error.v1", body)
