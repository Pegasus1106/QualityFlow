"""Canonical JSON and content hashing.

Canonical form: UTF-8 JSON, keys sorted, no insignificant whitespace, NaN/Infinity forbidden.
This is integrity binding inside the application (approval digests, payload hashes), not
an authentication scheme. It is tested against fixed vectors in tests/unit/test_canonical.py.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def content_digest(obj: Any) -> str:
    return sha256_hex(canonical_json(obj))


def file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()
