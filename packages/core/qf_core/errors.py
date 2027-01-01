from __future__ import annotations

from typing import Any

STATUS_BY_CODE = {
    "INVALID_INPUT": 422,
    "IDEMPOTENCY_CONFLICT": 409,
    "CONFLICT": 409,
    "UNAUTHENTICATED": 401,
    "FORBIDDEN": 403,
    "NOT_FOUND": 404,
    "QUOTA_EXCEEDED": 429,
    "BACKLOG_LIMIT": 503,
    "STALE_APPROVAL": 409,
    "MODEL_UNAVAILABLE": 503,
    "DEPENDENCY_UNAVAILABLE": 503,
    "BUDGET_EXHAUSTED": 429,
}


class QFError(Exception):
    """Typed application error mapped to the error.v1 contract."""

    def __init__(self, code: str, message: str, *, details: Any = None, retry_after_s: int | None = None):
        if code not in STATUS_BY_CODE:
            raise ValueError(f"unknown error code {code}")
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details
        self.retry_after_s = retry_after_s

    @property
    def status(self) -> int:
        return STATUS_BY_CODE[self.code]

    def body(self, request_id: str) -> dict[str, Any]:
        err: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details is not None:
            err["details"] = self.details
        if self.retry_after_s is not None:
            err["retry_after_s"] = self.retry_after_s
        return {"error": err, "request_id": request_id}
