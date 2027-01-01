"""Atomic LLM budget reservation (doc 03 §8).

Before each paid call, reserve a conservative worst-case cost with a single conditional
UPDATE. PostgreSQL's row lock plus re-evaluation of the WHERE clause under READ COMMITTED
means concurrent callers cannot reserve the same remaining balance. A call whose usage is
unknown (timeout) stays reserved with status 'unknown' until an operator reconciles it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import ROUND_UP, Decimal
from typing import Any

from sqlalchemy import Engine, text

from qf_core.db import one, tenant_tx
from qf_core.errors import QFError
from qf_core.settings import get_settings
from qf_core.telemetry import LLM_BUDGET

Q = Decimal("0.0001")


def period_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m")


def cost_usd(input_tokens: int, output_tokens: int, in_rate: float, out_rate: float) -> Decimal:
    c = Decimal(input_tokens) / Decimal(1_000_000) * Decimal(str(in_rate)) + Decimal(output_tokens) / Decimal(
        1_000_000
    ) * Decimal(str(out_rate))
    return c.quantize(Q, rounding=ROUND_UP)


def worst_case_call_usd() -> Decimal:
    s = get_settings()
    return cost_usd(
        s.llm_max_input_tokens, s.llm_max_output_tokens, s.bedrock_input_usd_per_mtok, s.bedrock_output_usd_per_mtok
    )


def ensure_budget(engine: Engine, tenant_id: str, limit_usd: float | None = None) -> dict[str, Any]:
    lim = Decimal(str(limit_usd if limit_usd is not None else get_settings().llm_monthly_limit_usd))
    p = period_now()
    with tenant_tx(engine, tenant_id) as conn:
        conn.execute(
            text(
                "INSERT INTO llm_budgets (tenant_id, period, limit_usd) VALUES (:t, :p, :l)"
                " ON CONFLICT (tenant_id, period) DO NOTHING"
            ),
            {"t": tenant_id, "p": p, "l": lim},
        )
        row = one(conn, "SELECT * FROM llm_budgets WHERE tenant_id = :t AND period = :p", {"t": tenant_id, "p": p})
    assert row is not None
    return row


def reserve(engine: Engine, tenant_id: str, amount: Decimal, investigation_id: str | None) -> str:
    p = period_now()
    amount = amount.quantize(Q, rounding=ROUND_UP)
    with tenant_tx(engine, tenant_id) as conn:
        row = one(
            conn,
            """UPDATE llm_budgets SET reserved_usd = reserved_usd + :x
               WHERE tenant_id = :t AND period = :p AND reserved_usd + spent_usd + :x <= limit_usd
               RETURNING limit_usd, reserved_usd, spent_usd""",
            {"t": tenant_id, "p": p, "x": amount},
        )
        if row is None:
            raise QFError("BUDGET_EXHAUSTED", "The assistant budget for this period cannot cover a worst-case call.")
        rid = one(
            conn,
            """INSERT INTO llm_reservations (tenant_id, period, investigation_id, reserved_usd, status)
                           VALUES (:t, :p, :i, :x, 'reserved') RETURNING id""",
            {"t": tenant_id, "p": p, "i": investigation_id, "x": amount},
        )
    LLM_BUDGET.labels("reserved").set(float(row["reserved_usd"]))
    assert rid is not None
    return str(rid["id"])


def reconcile(
    engine: Engine, tenant_id: str, reservation_id: str, input_tokens: int | None, output_tokens: int | None
) -> None:
    s = get_settings()
    with tenant_tx(engine, tenant_id) as conn:
        r = one(conn, "SELECT * FROM llm_reservations WHERE id = CAST(:id AS uuid) FOR UPDATE", {"id": reservation_id})
        if r is None or r["status"] != "reserved":
            return
        if input_tokens is None or output_tokens is None:
            conn.execute(text("UPDATE llm_reservations SET status = 'unknown' WHERE id = :id"), {"id": r["id"]})
            return
        actual = cost_usd(input_tokens, output_tokens, s.bedrock_input_usd_per_mtok, s.bedrock_output_usd_per_mtok)
        # Release the reservation and charge actual cost. Input is truncated to the reserved token ceiling, so
        # actual <= reserved in normal operation; an overrun is capped at the limit in the ledger and the true
        # amount stays on the reservation row for billing review.
        conn.execute(
            text("""UPDATE llm_budgets SET reserved_usd = reserved_usd - :r,
                        spent_usd = LEAST(limit_usd - (reserved_usd - :r), spent_usd + :a)
                    WHERE tenant_id = :t AND period = :p"""),
            {"r": r["reserved_usd"], "a": actual, "t": tenant_id, "p": r["period"]},
        )
        conn.execute(
            text(
                "UPDATE llm_reservations SET status = 'reconciled', actual_usd = :a, input_tokens = :i,"
                " output_tokens = :o WHERE id = :id"
            ),
            {"a": actual, "i": input_tokens, "o": output_tokens, "id": r["id"]},
        )
