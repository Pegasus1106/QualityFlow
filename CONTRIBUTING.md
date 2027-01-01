# Contributing

1. Run `make lint test` before opening a pull request; run `make test-integration test-streaming` for anything touching
   persistence, delivery, releases, or tenancy.
2. Schema changes are expand/contract Alembic migrations in `db/migrations/versions/`. Never edit a released migration;
   add a new one. Every new tenant table needs `tenant_id`, `ENABLE`/`FORCE ROW LEVEL SECURITY`, and a policy.
3. Event or envelope contract changes need a new schema version plus valid and invalid fixtures in
   `packages/contracts/examples/`.
4. Assistant changes: edit `qf_agent/scenarios/build_scenarios.py`, regenerate with `make scenarios`, and keep every
   case passing. No new tool may mutate state beyond writing a draft proposal.
5. Quantitative claims in docs must link to a report in `docs/evidence/` produced by a command in this repository.
6. Never commit credentials, `.env`, Terraform state or plans, the AI4I CSV, or backups.
