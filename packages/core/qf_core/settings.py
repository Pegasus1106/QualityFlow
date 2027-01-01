from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration. Every value can be set through a QF_-prefixed environment variable.

    Capacity values are reviewed starting settings from the plan (doc 02 §6), not measured limits.
    """

    model_config = SettingsConfigDict(env_prefix="QF_", env_file=None, extra="ignore")

    env: Literal["local", "test", "demo", "aws-demo"] = "local"
    database_url: str = "postgresql+psycopg://qf_app:qf_app_local@localhost:55432/qualityflow"
    worker_database_url: str = "postgresql+psycopg://qf_worker:qf_worker_local@localhost:55432/qualityflow"
    db_pool_size: int = 5

    jwt_secret: SecretStr = SecretStr("local-dev-only-change-me-0123456789abcdef")
    jwt_ttl_minutes: int = 60
    jwt_issuer: str = "qualityflow"

    artifact_root: str = "./.artifacts"
    artifact_backend: Literal["local", "s3"] = "local"
    artifact_s3_bucket: str | None = None
    artifact_s3_prefix: str = "qualityflow"

    delivery_mode: Literal["direct", "kafka"] = "direct"
    kafka_bootstrap: str = "localhost:59092"
    kafka_topic: str = "qualityflow.readings.v1"
    kafka_dlq_topic: str = "qualityflow.readings.dlq.v1"
    kafka_group: str = "qualityflow.scorers.v1"

    mlflow_tracking_uri: str | None = None

    # Admission control (doc 02 §6)
    outbox_warning_pending: int = 1000
    outbox_warning_age_s: int = 60
    outbox_stop_pending: int = 10000
    tenant_pending_quota: int = 5000
    replay_max_events: int = 100_000
    event_max_future_skew_s: int = 24 * 3600

    # Worker behavior
    job_lease_s: int = 60
    job_heartbeat_s: int = 10
    outbox_lease_s: int = 30
    scoring_max_attempts: int = 3
    detector_interval_s: int = 15

    # Assistant / LLM cost control (doc 03 §8). Paid calls are off by default.
    paid_llm_enabled: bool = False
    bedrock_model_id: str | None = None
    bedrock_region: str = "us-east-1"
    bedrock_input_usd_per_mtok: float = 0.0
    bedrock_output_usd_per_mtok: float = 0.0
    llm_monthly_limit_usd: float = Field(default=5.0, ge=0)
    llm_max_output_tokens: int = 800
    llm_max_input_tokens: int = 6000
    llm_max_turns: int = 4
    llm_timeout_s: int = 30

    demo_faults_enabled: bool = True
    grafana_url: str = "http://localhost:3000"
    otel_endpoint: str | None = None
    service_name: str = "qualityflow"

    @model_validator(mode="after")
    def _no_local_defaults_outside_local(self) -> Settings:
        if self.env in ("local", "test"):
            return self
        problems = []
        if (
            self.jwt_secret.get_secret_value().startswith("local-dev-only")
            or len(self.jwt_secret.get_secret_value()) < 32
        ):
            problems.append("QF_JWT_SECRET must be a non-default value of at least 32 characters")
        for name in ("database_url", "worker_database_url"):
            if "_local@" in getattr(self, name):
                problems.append(f"QF_{name.upper()} uses a committed local password")
        if problems:
            raise ValueError(f"refusing to start with QF_ENV={self.env}: " + "; ".join(problems))
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
