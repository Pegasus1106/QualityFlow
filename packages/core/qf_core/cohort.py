"""Stable cohort assignment for controlled rollouts.

A deterministic hash of (tenant, simulated device, policy salt) maps to a bucket in
[0, 10000). The event is routed to the candidate when bucket < candidate_percent * 100.
Stable simulated devices give repeatability; they are not independent experimental units.
"""

from __future__ import annotations

import hashlib

BUCKETS = 10_000


def bucket(tenant_id: str, device_id: str, salt: str) -> int:
    digest = hashlib.sha256(f"{tenant_id}|{device_id}|{salt}".encode()).digest()
    return int.from_bytes(digest[:8], "big") % BUCKETS


def assign(tenant_id: str, device_id: str, salt: str, candidate_percent: int, has_candidate: bool) -> str:
    if not has_candidate or candidate_percent <= 0:
        return "champion"
    if not 0 <= candidate_percent <= 100:
        raise ValueError("candidate_percent must be within 0..100")
    return "candidate" if bucket(tenant_id, device_id, salt) < candidate_percent * (BUCKETS // 100) else "champion"
