"""AI4I 2020 parsing, feature allowlist, and the blocked source-order split protocol."""

from __future__ import annotations

import csv
import io
import math
from dataclasses import dataclass, field
from typing import Any

from qf_contracts import CATEGORIES, FEATURE_ALLOWLIST, NUMERIC_FEATURES

PARSER_VERSION = "ai4i-csv-parser/1"
SPLIT_PROTOCOL = "blocked_source_order_60_20_20/v1"

# Source column -> contract feature name. Only these columns can ever become model features.
FEATURE_COLUMNS: dict[str, str] = {
    "Type": "type",
    "Air temperature [K]": "air_temperature_k",
    "Process temperature [K]": "process_temperature_k",
    "Rotational speed [rpm]": "rotational_speed_rpm",
    "Torque [Nm]": "torque_nm",
    "Tool wear [min]": "tool_wear_min",
}
TARGET_COLUMN = "Machine failure"
# Identifiers and failure-mode columns derived from the target: accepted in the file, never used as features.
EXCLUDED_COLUMNS = ("UDI", "Product ID", "TWF", "HDF", "PWF", "OSF", "RNF")

BOUNDS: dict[str, tuple[float, float]] = {
    "air_temperature_k": (250, 350),
    "process_temperature_k": (250, 400),
    "rotational_speed_rpm": (0, 5000),
    "torque_nm": (0, 200),
    "tool_wear_min": (0, 1000),
}
MAX_ROW_ERRORS_REPORTED = 50

assert tuple(FEATURE_COLUMNS.values()) == FEATURE_ALLOWLIST
assert set(BOUNDS) == set(NUMERIC_FEATURES)


@dataclass
class ParseResult:
    features: list[dict[str, Any]] = field(default_factory=list)
    labels: list[int] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    error_count: int = 0
    ignored_columns: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.error_count == 0 and len(self.features) > 0


def _err(result: ParseResult, row: int | None, column: str | None, message: str) -> None:
    result.error_count += 1
    if len(result.errors) < MAX_ROW_ERRORS_REPORTED:
        result.errors.append({"row": row, "column": column, "message": message})


def parse_ai4i_csv(raw: bytes) -> ParseResult:
    result = ParseResult()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        _err(result, None, None, "file is not UTF-8 text")
        return result
    reader = csv.DictReader(io.StringIO(text))
    header = reader.fieldnames or []
    missing = [c for c in [*FEATURE_COLUMNS, TARGET_COLUMN] if c not in header]
    unknown = [c for c in header if c not in FEATURE_COLUMNS and c != TARGET_COLUMN and c not in EXCLUDED_COLUMNS]
    for c in missing:
        _err(result, None, c, "required column is missing")
    for c in unknown:
        _err(result, None, c, "unknown column; only the documented AI4I columns are accepted")
    if missing or unknown:
        return result
    result.ignored_columns = [c for c in header if c in EXCLUDED_COLUMNS]

    for i, row in enumerate(reader):
        feats: dict[str, Any] = {}
        bad = False
        t = (row.get("Type") or "").strip()
        if t not in CATEGORIES:
            _err(result, i, "Type", f"expected one of {', '.join(CATEGORIES)}")
            bad = True
        feats["type"] = t
        for col, name in FEATURE_COLUMNS.items():
            if name == "type":
                continue
            rawv = (row.get(col) or "").strip()
            if rawv == "":
                _err(result, i, col, "missing value")
                bad = True
                continue
            try:
                v = float(rawv)
            except ValueError:
                _err(result, i, col, f"not a number: {rawv[:20]!r}")
                bad = True
                continue
            lo, hi = BOUNDS[name]
            if not math.isfinite(v) or not lo <= v <= hi:
                _err(result, i, col, f"outside engineering bounds [{lo}, {hi}]")
                bad = True
                continue
            feats[name] = v
        target = (row.get(TARGET_COLUMN) or "").strip()
        if target not in ("0", "1"):
            _err(result, i, TARGET_COLUMN, "target must be 0 or 1")
            bad = True
        if not bad:
            result.features.append(feats)
            result.labels.append(int(target))
    if not result.features and result.error_count == 0:
        _err(result, None, None, "file contains no data rows")
    return result


def blocked_split(n: int) -> dict[str, tuple[int, int]]:
    """First 60% train, next 20% validation, final 20% locked test, in source order."""
    a, b = int(n * 0.6), int(n * 0.8)
    return {"train": (0, a), "validation": (a, b), "test": (b, n)}


def split_counts(labels: list[int], boundaries: dict[str, tuple[int, int]]) -> dict[str, dict[str, int]]:
    out = {}
    for name, (lo, hi) in boundaries.items():
        seg = labels[lo:hi]
        pos = sum(seg)
        out[name] = {"rows": len(seg), "positive": pos, "negative": len(seg) - pos}
    return out


def training_ranges(features: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    """Observed training-distribution ranges, used for out-of-distribution warnings (not rejection)."""
    out = {}
    for k in NUMERIC_FEATURES:
        vals = [float(f[k]) for f in features]
        out[k] = {"min": min(vals), "max": max(vals)}
    return out
