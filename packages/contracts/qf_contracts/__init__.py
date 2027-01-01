"""Versioned JSON Schema contracts and strict validation helpers.

The JSON Schema files in ``packages/contracts/schemas`` are the source of truth. Pydantic
models elsewhere mirror them for FastAPI/OpenAPI, and tests assert both agree on fixtures.
"""

from __future__ import annotations

import json
import math
import os
import re
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

SCHEMA_DIR = Path(os.environ.get("QF_SCHEMA_DIR", Path(__file__).resolve().parent.parent / "schemas"))

FEATURE_ALLOWLIST: tuple[str, ...] = (
    "type",
    "air_temperature_k",
    "process_temperature_k",
    "rotational_speed_rpm",
    "torque_nm",
    "tool_wear_min",
)
NUMERIC_FEATURES: tuple[str, ...] = FEATURE_ALLOWLIST[1:]
CATEGORIES: tuple[str, ...] = ("L", "M", "H")
MAX_EVENT_BYTES = 16 * 1024
MAX_DATASET_BYTES = 20 * 1024 * 1024


class ContractError(ValueError):
    def __init__(self, errors: list[dict[str, str]]):
        super().__init__("; ".join(f"{e['path']}: {e['message']}" for e in errors))
        self.errors = errors


@cache
def load_schema(name: str) -> dict[str, Any]:
    path = SCHEMA_DIR / f"{name}.json"
    with path.open(encoding="utf-8") as fh:
        schema: dict[str, Any] = json.load(fh)
    Draft202012Validator.check_schema(schema)
    return schema


@cache
def _validator(name: str) -> Draft202012Validator:
    return Draft202012Validator(load_schema(name), format_checker=FormatChecker())


def _reject_constant(value: str) -> Any:
    raise ContractError([{"path": "$", "message": f"non-finite number {value} is not allowed"}])


def parse_json_strict(raw: bytes, max_bytes: int = MAX_EVENT_BYTES) -> Any:
    """Parse JSON rejecting NaN/Infinity and oversize payloads."""
    if len(raw) > max_bytes:
        raise ContractError([{"path": "$", "message": f"payload exceeds {max_bytes} bytes"}])
    try:
        return json.loads(raw, parse_constant=_reject_constant)
    except json.JSONDecodeError as exc:
        raise ContractError([{"path": "$", "message": f"invalid JSON: {exc.msg}"}]) from exc


def validate(name: str, doc: Any) -> None:
    errors = []
    for err in sorted(_validator(name).iter_errors(doc), key=lambda e: list(e.path)):
        path = "$" + "".join(f"[{p!r}]" if isinstance(p, int) else f".{p}" for p in err.path)
        errors.append({"path": path, "message": err.message})
    # JSON Schema cannot express finiteness; Python floats can still be inf/nan.
    feats = doc.get("features") if isinstance(doc, dict) else None
    if isinstance(feats, dict):
        for key in NUMERIC_FEATURES:
            v = feats.get(key)
            if isinstance(v, float) and not math.isfinite(v):
                errors.append({"path": f"$.features.{key}", "message": "must be a finite number"})
            if isinstance(v, bool):
                errors.append({"path": f"$.features.{key}", "message": "booleans are not numbers"})
    # jsonschema only checks "date-time" when optional extras are installed; enforce RFC 3339 explicitly.
    if name == "reading_event.v1" and isinstance(doc, dict) and isinstance(doc.get("observed_at"), str):
        if not _is_rfc3339(doc["observed_at"]):
            errors.append({"path": "$.observed_at", "message": "must be an RFC 3339 timestamp with a UTC offset"})
    if errors:
        raise ContractError(errors)


_RFC3339 = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?(Z|[+-]\d{2}:\d{2})$")


def _is_rfc3339(value: str) -> bool:
    if not _RFC3339.match(value):
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def validate_event(doc: Any) -> None:
    validate("reading_event.v1", doc)
