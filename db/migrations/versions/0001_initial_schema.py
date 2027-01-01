"""Initial QualityFlow schema, grants, and row-level security.

Revision ID: 0001
Create Date: 2027-01-01

Roles (created by db/init/00-roles.sh, not by this migration):
  qf_owner  - owns tables, runs migrations. Bypasses RLS as owner unless FORCE is set; FORCE is set,
              but owner/superuser access is an operator boundary, not an application path.
  qf_app    - API role. NOBYPASSRLS. Tenant rows only via app.tenant_id.
  qf_worker - worker role. NOBYPASSRLS. Tenant rows via app.tenant_id, plus system queues
              (jobs, outbox, dlq_records) across tenants so it can lease work.
"""

from __future__ import annotations

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

TENANT = "nullif(current_setting('app.tenant_id', true), '')::uuid"

SCHEMA = r"""
CREATE TABLE tenants (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  slug text NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9-]{3,40}$'),
  name text NOT NULL,
  is_demo boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE users (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  username text NOT NULL UNIQUE CHECK (username ~ '^[a-z0-9_.-]{3,40}$'),
  display_name text NOT NULL,
  password_hash text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE memberships (
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  role text NOT NULL CHECK (role IN ('viewer', 'engineer', 'admin')),
  PRIMARY KEY (tenant_id, user_id)
);

CREATE TABLE datasets (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  name text NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
  status text NOT NULL CHECK (status IN ('queued', 'validating', 'valid', 'invalid')),
  content_sha256 text NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
  byte_size integer NOT NULL CHECK (byte_size > 0),
  row_count integer,
  parser_version text NOT NULL,
  source jsonb NOT NULL DEFAULT '{}'::jsonb,
  manifest jsonb,
  validation_errors jsonb,
  raw_csv bytea,
  created_by uuid REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, content_sha256),
  UNIQUE (tenant_id, id)
);

-- Features and labels are stored separately so labels travel a distinct path.
CREATE TABLE dataset_rows (
  tenant_id uuid NOT NULL,
  dataset_id uuid NOT NULL,
  source_row integer NOT NULL CHECK (source_row >= 0),
  features jsonb NOT NULL,
  PRIMARY KEY (dataset_id, source_row),
  FOREIGN KEY (tenant_id, dataset_id) REFERENCES datasets(tenant_id, id) ON DELETE CASCADE
);

CREATE TABLE dataset_labels (
  tenant_id uuid NOT NULL,
  dataset_id uuid NOT NULL,
  source_row integer NOT NULL,
  machine_failure smallint NOT NULL CHECK (machine_failure IN (0, 1)),
  PRIMARY KEY (dataset_id, source_row),
  FOREIGN KEY (dataset_id, source_row) REFERENCES dataset_rows(dataset_id, source_row) ON DELETE CASCADE
);

CREATE TABLE split_manifests (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  dataset_id uuid NOT NULL,
  protocol text NOT NULL,
  boundaries jsonb NOT NULL,
  counts jsonb NOT NULL,
  manifest_sha256 text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (dataset_id, protocol),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, dataset_id) REFERENCES datasets(tenant_id, id) ON DELETE CASCADE
);

CREATE TABLE model_versions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  name text NOT NULL,
  version integer NOT NULL CHECK (version > 0),
  algorithm text NOT NULL,
  is_fixture boolean NOT NULL DEFAULT false,
  artifact_uri text NOT NULL,
  artifact_sha256 text NOT NULL CHECK (artifact_sha256 ~ '^[0-9a-f]{64}$'),
  threshold double precision NOT NULL CHECK (threshold > 0 AND threshold < 1),
  feature_schema jsonb NOT NULL,
  params jsonb NOT NULL DEFAULT '{}'::jsonb,
  provenance jsonb NOT NULL DEFAULT '{}'::jsonb,
  dataset_id uuid,
  split_manifest_id uuid,
  training_job_id uuid,
  mlflow_run_id text,
  mlflow_model_name text,
  mlflow_model_version text,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, name, version),
  UNIQUE (tenant_id, id),
  UNIQUE (training_job_id)
);

CREATE TABLE evaluations (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  model_version_id uuid NOT NULL,
  baseline_model_version_id uuid,
  kind text NOT NULL CHECK (kind IN ('validation', 'final_test')),
  verdict text NOT NULL CHECK (verdict IN ('pass', 'fail', 'inconclusive')),
  report jsonb NOT NULL,
  gates jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, model_version_id) REFERENCES model_versions(tenant_id, id) ON DELETE CASCADE
);
-- The locked test split may be evaluated exactly once per model version.
CREATE UNIQUE INDEX evaluations_one_final_test ON evaluations (model_version_id) WHERE kind = 'final_test';
CREATE INDEX evaluations_by_model ON evaluations (tenant_id, model_version_id, created_at DESC);

CREATE TABLE release_policies (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  generation integer NOT NULL CHECK (generation >= 0),
  champion_version_id uuid NOT NULL,
  candidate_version_id uuid,
  candidate_percent integer NOT NULL DEFAULT 0 CHECK (candidate_percent BETWEEN 0 AND 50),
  assignment_salt text NOT NULL,
  action_id uuid,
  evaluation_id uuid,
  snapshot jsonb NOT NULL,
  activated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, generation),
  UNIQUE (tenant_id, id),
  CHECK ((candidate_version_id IS NULL) = (candidate_percent = 0)),
  CHECK (candidate_version_id IS DISTINCT FROM champion_version_id),
  FOREIGN KEY (tenant_id, champion_version_id) REFERENCES model_versions(tenant_id, id),
  FOREIGN KEY (tenant_id, candidate_version_id) REFERENCES model_versions(tenant_id, id)
);

-- Single row per tenant; acceptance takes FOR SHARE, the executor takes FOR UPDATE + CAS.
CREATE TABLE release_heads (
  tenant_id uuid PRIMARY KEY REFERENCES tenants(id) ON DELETE CASCADE,
  generation integer NOT NULL,
  policy_id uuid NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (tenant_id, policy_id) REFERENCES release_policies(tenant_id, id)
);

CREATE TABLE processing_runs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  kind text NOT NULL CHECK (kind IN ('canonical', 'backfill')),
  purpose text NOT NULL,
  source jsonb NOT NULL DEFAULT '{}'::jsonb,
  pinned_model_version_id uuid,
  event_limit integer CHECK (event_limit BETWEEN 1 AND 100000),
  action_id uuid,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  CHECK (kind = 'canonical' OR pinned_model_version_id IS NOT NULL)
);
CREATE UNIQUE INDEX processing_runs_one_canonical ON processing_runs (tenant_id) WHERE kind = 'canonical';

CREATE TABLE ingest_events (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  event_id uuid NOT NULL,
  device_id text NOT NULL,
  observed_at timestamptz NOT NULL,
  schema_version integer NOT NULL,
  dataset_version text,
  features jsonb NOT NULL,
  payload_hash text NOT NULL CHECK (payload_hash ~ '^[0-9a-f]{64}$'),
  warnings jsonb NOT NULL DEFAULT '[]'::jsonb,
  source text NOT NULL DEFAULT 'api' CHECK (source IN ('api', 'replay')),
  replay_job_id uuid,
  accepted_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  accepted_by uuid,
  request_id text,
  trace_id text,
  UNIQUE (tenant_id, event_id),
  UNIQUE (tenant_id, id)
);
CREATE INDEX ingest_events_tenant_time ON ingest_events (tenant_id, accepted_at DESC, id);
CREATE INDEX ingest_events_device ON ingest_events (tenant_id, device_id, accepted_at DESC);

CREATE TABLE processing_assignments (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  processing_run_id uuid NOT NULL,
  event_id uuid NOT NULL,
  model_version_id uuid NOT NULL,
  policy_generation integer NOT NULL,
  cohort text NOT NULL CHECK (cohort IN ('champion', 'candidate', 'pinned')),
  status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'processed', 'failed')),
  attempts integer NOT NULL DEFAULT 0,
  last_error text,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  processed_at timestamptz,
  UNIQUE (tenant_id, processing_run_id, event_id),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, processing_run_id) REFERENCES processing_runs(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, event_id) REFERENCES ingest_events(tenant_id, event_id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, model_version_id) REFERENCES model_versions(tenant_id, id)
);
CREATE INDEX assignments_event ON processing_assignments (tenant_id, event_id);
CREATE INDEX assignments_open ON processing_assignments (tenant_id, created_at) WHERE status = 'queued';

CREATE TABLE outbox (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  assignment_id uuid NOT NULL,
  topic text NOT NULL,
  message_key text NOT NULL,
  payload jsonb NOT NULL,
  headers jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  published_at timestamptz,
  lease_owner text,
  lease_expires_at timestamptz,
  attempts integer NOT NULL DEFAULT 0,
  last_error text
);
CREATE INDEX outbox_pending ON outbox (created_at) WHERE published_at IS NULL;
CREATE INDEX outbox_assignment ON outbox (assignment_id);

CREATE TABLE predictions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  processing_run_id uuid NOT NULL,
  event_id uuid NOT NULL,
  model_version_id uuid NOT NULL,
  assignment_id uuid NOT NULL,
  policy_generation integer NOT NULL,
  cohort text NOT NULL,
  score double precision NOT NULL CHECK (score >= 0 AND score <= 1),
  threshold double precision NOT NULL,
  predicted_label smallint NOT NULL CHECK (predicted_label IN (0, 1)),
  is_fixture boolean NOT NULL,
  fault_injected boolean NOT NULL DEFAULT false,
  accepted_at timestamptz NOT NULL,
  scored_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  score_latency_ms double precision NOT NULL,
  e2e_latency_ms double precision NOT NULL,
  worker text NOT NULL,
  trace_id text,
  UNIQUE (tenant_id, processing_run_id, event_id, model_version_id),
  FOREIGN KEY (tenant_id, assignment_id) REFERENCES processing_assignments(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, model_version_id) REFERENCES model_versions(tenant_id, id)
);
CREATE INDEX predictions_tenant_time ON predictions (tenant_id, scored_at DESC, id);
CREATE INDEX predictions_model_time ON predictions (tenant_id, model_version_id, scored_at DESC);

CREATE TABLE scoring_errors (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  event_id uuid NOT NULL,
  assignment_id uuid NOT NULL,
  model_version_id uuid NOT NULL,
  error_type text NOT NULL,
  message text NOT NULL,
  fault_injected boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX scoring_errors_time ON scoring_errors (tenant_id, created_at DESC);

CREATE TABLE labels (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  event_id uuid NOT NULL,
  label smallint NOT NULL CHECK (label IN (0, 1)),
  label_version integer NOT NULL DEFAULT 1 CHECK (label_version > 0),
  source text NOT NULL,
  available_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  UNIQUE (tenant_id, event_id, label_version),
  FOREIGN KEY (tenant_id, event_id) REFERENCES ingest_events(tenant_id, event_id) ON DELETE CASCADE
);

CREATE TABLE jobs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  kind text NOT NULL CHECK (kind IN ('dataset_validate', 'train', 'final_evaluate', 'replay', 'backfill', 'investigate')),
  status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
  payload jsonb NOT NULL,
  result jsonb,
  error jsonb,
  progress jsonb,
  attempts integer NOT NULL DEFAULT 0,
  max_attempts integer NOT NULL DEFAULT 3 CHECK (max_attempts BETWEEN 1 AND 10),
  lease_owner text,
  lease_generation bigint NOT NULL DEFAULT 0,
  lease_expires_at timestamptz,
  heartbeat_at timestamptz,
  run_after timestamptz NOT NULL DEFAULT now(),
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  UNIQUE (tenant_id, id)
);
CREATE INDEX jobs_ready ON jobs (run_after) WHERE status = 'queued';
CREATE INDEX jobs_leased ON jobs (lease_expires_at) WHERE status = 'running';
-- One active training job and one active replay per tenant (doc 02 §6).
CREATE UNIQUE INDEX jobs_one_active_per_kind ON jobs (tenant_id, kind)
  WHERE status IN ('queued', 'running') AND kind IN ('train', 'replay', 'backfill');

CREATE TABLE idempotency_keys (
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  route text NOT NULL,
  key text NOT NULL CHECK (length(key) BETWEEN 8 AND 128),
  actor_id uuid NOT NULL,
  request_hash text NOT NULL,
  response_status integer NOT NULL,
  response_body jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, route, key)
);

CREATE TABLE incidents (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  title text NOT NULL,
  kind text NOT NULL,
  severity text NOT NULL CHECK (severity IN ('info', 'warning', 'critical')),
  status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'mitigated', 'resolved')),
  dedupe_key text NOT NULL,
  evidence jsonb NOT NULL DEFAULT '[]'::jsonb,
  timeline jsonb NOT NULL DEFAULT '[]'::jsonb,
  opened_at timestamptz NOT NULL DEFAULT now(),
  resolved_at timestamptz,
  UNIQUE (tenant_id, id)
);
CREATE UNIQUE INDEX incidents_open_dedupe ON incidents (tenant_id, dedupe_key) WHERE status = 'open';

CREATE TABLE action_proposals (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  action_type text NOT NULL CHECK (action_type IN ('release_change', 'rollback', 'backfill')),
  content jsonb NOT NULL,
  content_digest text NOT NULL CHECK (content_digest ~ '^[0-9a-f]{64}$'),
  status text NOT NULL CHECK (status IN ('draft', 'pending_approval', 'approved', 'rejected', 'applying',
                                          'active', 'failed', 'stale', 'expired', 'rolled_back', 'superseded')),
  expected_generation integer NOT NULL,
  expires_at timestamptz NOT NULL,
  proposed_by uuid NOT NULL,
  proposed_via text NOT NULL CHECK (proposed_via IN ('user', 'assistant')),
  incident_id uuid,
  evaluation_verdict text,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id)
);

CREATE TABLE approvals (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  proposal_id uuid NOT NULL,
  content_digest text NOT NULL,
  decision text NOT NULL CHECK (decision IN ('approved', 'rejected')),
  decided_by uuid NOT NULL,
  comment text,
  expires_at timestamptz NOT NULL,
  revoked_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, proposal_id) REFERENCES action_proposals(tenant_id, id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX approvals_one_decision ON approvals (proposal_id) WHERE revoked_at IS NULL;

CREATE TABLE actions (
  id uuid PRIMARY KEY,                -- equals proposal id: one durable action per proposal
  tenant_id uuid NOT NULL,
  approval_id uuid NOT NULL,
  status text NOT NULL CHECK (status IN ('applying', 'succeeded', 'failed')),
  result jsonb,
  executed_by uuid NOT NULL,
  started_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  UNIQUE (approval_id),
  FOREIGN KEY (tenant_id, id) REFERENCES action_proposals(tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, approval_id) REFERENCES approvals(tenant_id, id) ON DELETE CASCADE
);

CREATE TABLE action_attempts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  proposal_id uuid NOT NULL,
  actor_id uuid,
  outcome text NOT NULL CHECK (outcome IN ('succeeded', 'rejected', 'stale', 'failed', 'idempotent_replay')),
  reason text,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE investigations (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  incident_id uuid NOT NULL,
  job_id uuid,
  provider text NOT NULL,
  is_fixture boolean NOT NULL,
  status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'succeeded', 'failed')),
  result jsonb,
  tool_calls jsonb NOT NULL DEFAULT '[]'::jsonb,
  usage jsonb,
  requested_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (tenant_id, incident_id) REFERENCES incidents(tenant_id, id) ON DELETE CASCADE
);

CREATE TABLE llm_budgets (
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  period text NOT NULL CHECK (period ~ '^[0-9]{4}-[0-9]{2}$'),
  limit_usd numeric(10, 4) NOT NULL CHECK (limit_usd >= 0),
  reserved_usd numeric(10, 4) NOT NULL DEFAULT 0 CHECK (reserved_usd >= 0),
  spent_usd numeric(10, 4) NOT NULL DEFAULT 0 CHECK (spent_usd >= 0),
  PRIMARY KEY (tenant_id, period),
  CHECK (reserved_usd + spent_usd <= limit_usd)
);

CREATE TABLE llm_reservations (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  period text NOT NULL,
  investigation_id uuid,
  reserved_usd numeric(10, 4) NOT NULL,
  actual_usd numeric(10, 4),
  status text NOT NULL CHECK (status IN ('reserved', 'reconciled', 'unknown')),
  input_tokens integer,
  output_tokens integer,
  created_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (tenant_id, period) REFERENCES llm_budgets(tenant_id, period)
);

CREATE TABLE demo_faults (
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  model_version_id uuid NOT NULL,
  latency_ms integer NOT NULL DEFAULT 0 CHECK (latency_ms BETWEEN 0 AND 2000),
  error_rate double precision NOT NULL DEFAULT 0 CHECK (error_rate BETWEEN 0 AND 1),
  enabled boolean NOT NULL DEFAULT true,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, model_version_id),
  FOREIGN KEY (tenant_id, model_version_id) REFERENCES model_versions(tenant_id, id) ON DELETE CASCADE
);

-- Dead-letter ledger. tenant_id may be NULL for records whose tenant could not be trusted.
CREATE TABLE dlq_records (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid,
  source text NOT NULL,
  failure_type text NOT NULL,
  detail text NOT NULL,
  event_ref jsonb NOT NULL,
  attempts integer NOT NULL DEFAULT 1,
  correlation_id text,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX dlq_time ON dlq_records (created_at DESC);

CREATE TABLE audit_events (
  id bigserial PRIMARY KEY,
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  actor_id uuid,
  actor_kind text NOT NULL CHECK (actor_kind IN ('user', 'system', 'assistant')),
  action text NOT NULL,
  target_type text NOT NULL,
  target_id text,
  outcome text NOT NULL DEFAULT 'succeeded',
  details jsonb NOT NULL DEFAULT '{}'::jsonb,
  request_id text,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX audit_tenant_time ON audit_events (tenant_id, created_at DESC, id DESC);

-- Global backlog view for admission control without exposing other tenants' rows.
CREATE FUNCTION qf_outbox_stats() RETURNS TABLE (pending bigint, oldest_age_s double precision)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
  SELECT count(*), COALESCE(EXTRACT(EPOCH FROM (clock_timestamp() - min(created_at))), 0)
  FROM outbox WHERE published_at IS NULL
$$;
REVOKE ALL ON FUNCTION qf_outbox_stats() FROM PUBLIC;
"""

TENANT_TABLES = [
    "datasets",
    "dataset_rows",
    "dataset_labels",
    "split_manifests",
    "model_versions",
    "evaluations",
    "release_policies",
    "release_heads",
    "processing_runs",
    "ingest_events",
    "processing_assignments",
    "predictions",
    "scoring_errors",
    "labels",
    "idempotency_keys",
    "incidents",
    "action_proposals",
    "approvals",
    "actions",
    "action_attempts",
    "investigations",
    "llm_budgets",
    "llm_reservations",
    "demo_faults",
    "audit_events",
    "jobs",
    "outbox",
]
SYSTEM_QUEUE_TABLES = ["jobs", "outbox"]


def upgrade() -> None:
    op.execute(SCHEMA)

    op.execute("GRANT USAGE ON SCHEMA public TO qf_app, qf_worker")
    op.execute("GRANT SELECT ON tenants, users, memberships TO qf_app, qf_worker")
    op.execute("GRANT EXECUTE ON FUNCTION qf_outbox_stats() TO qf_app, qf_worker")
    op.execute("GRANT USAGE ON SEQUENCE audit_events_id_seq TO qf_app, qf_worker")

    rw = [t for t in TENANT_TABLES if t != "audit_events"]
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {', '.join(rw)} TO qf_app, qf_worker")
    # Deletes are limited to ephemeral idempotency keys and the demo fault toggle.
    op.execute("GRANT DELETE ON idempotency_keys, demo_faults TO qf_app")
    # Audit history is append-only for application roles.
    op.execute("GRANT SELECT, INSERT ON audit_events TO qf_app, qf_worker")
    op.execute("GRANT SELECT, INSERT ON dlq_records TO qf_worker")
    op.execute("GRANT SELECT ON dlq_records TO qf_app")

    for t in TENANT_TABLES:
        op.execute(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {t} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {t}_tenant ON {t} TO qf_app, qf_worker "
            f"USING (tenant_id = {TENANT}) WITH CHECK (tenant_id = {TENANT})"
        )
    for t in SYSTEM_QUEUE_TABLES:
        op.execute(f"CREATE POLICY {t}_worker_queue ON {t} TO qf_worker USING (true) WITH CHECK (true)")
    # FORCE RLS applies to the owner as well; qf_outbox_stats() runs as owner and needs a global count.
    op.execute("CREATE POLICY outbox_owner_stats ON outbox FOR SELECT TO qf_owner USING (true)")

    op.execute("ALTER TABLE dlq_records ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE dlq_records FORCE ROW LEVEL SECURITY")
    op.execute("CREATE POLICY dlq_worker ON dlq_records TO qf_worker USING (true) WITH CHECK (true)")
    op.execute(f"CREATE POLICY dlq_app_read ON dlq_records FOR SELECT TO qf_app USING (tenant_id = {TENANT})")


def downgrade() -> None:
    # Expand/contract policy: destructive down-migrations are not part of application rollback.
    raise RuntimeError("Downgrade of the initial schema is intentionally unsupported; restore from backup.")
