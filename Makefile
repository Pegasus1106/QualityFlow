# QualityFlow developer and operator interface. Every target runs locally through Docker;
# no target calls AWS or a paid LLM unless its name says so.
SHELL := /bin/bash
# Local secrets live in .env (git-ignored, created by `make env`). Loaded into the environment for Compose and tools.
-include .env
export
C := deploy/compose
CORE := docker compose -f $(C)/compose.yaml
FULL := docker compose -f $(C)/compose.yaml -f $(C)/compose.streaming.yaml -f $(C)/compose.mlflow.yaml -f $(C)/compose.observability.yaml
STREAM := docker compose -f $(C)/compose.yaml -f $(C)/compose.streaming.yaml
IMG := qualityflow/python:$(or $(QF_IMAGE_TAG),dev)
export QF_CODE_VERSION ?= $(shell git rev-parse --short=12 HEAD 2>/dev/null)
NET := qualityflow_default
RUN := docker run --rm -u root -v "$(CURDIR)":/app -w /app -e QF_DEMO_PASSWORD
RUNDB := $(RUN) --network $(NET) -e QF_TEST_PG_HOST=postgres -e QF_TEST_PG_PORT=5432 -e QF_TEST_KAFKA=kafka:9092
OWNER_URL := postgresql+psycopg://qf_owner:$${QF_OWNER_PASSWORD:-qf_owner_local}@postgres:5432/qualityflow

.PHONY: help env bootstrap build fetch-data dev-core dev-streaming dev-full seed-demo demo-smoke test test-db \
        test-integration test-streaming test-resilience test-web e2e lint typecheck benchmark backup \
        restore-check demo-reset stop logs ps scenarios clean-test

help:
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-18s %s\n", $$1, $$2}'

env: ## Create .env with freshly generated local secrets (never overwrites)
	scripts/make-env.sh

bootstrap: env ## Create .env, verify tools, build images, install web deps from the lock file
	@command -v docker >/dev/null || { echo "docker is required"; exit 1; }
	@docker compose version >/dev/null || { echo "docker compose v2 is required"; exit 1; }
	@command -v node >/dev/null || echo "node not found: web dev server/tests need Node 24 (the web image builds without it)"
	$(MAKE) build
	@if command -v npm >/dev/null; then cd apps/web && npm ci --no-audit --no-fund; fi

build: ## Build the Python and web images
	$(FULL) build

fetch-data: ## Download AI4I 2020 from UCI and verify its SHA-256 against data/ai4i.manifest.json
	$(RUN) $(IMG) python -m demo.fetch_ai4i

dev-core: ## Start UI/API/DB/jobs worker/direct dispatcher (no Kafka)
	$(CORE) up -d --wait
	@echo "UI http://127.0.0.1:5173  API http://127.0.0.1:8000/api/v1/docs"

dev-streaming: ## Core + single-broker Kafka, Kafka relay and scorer
	QF_DELIVERY_MODE=kafka $(STREAM) up -d --wait

dev-full: ## Core + Kafka + MLflow + OTel/Prometheus/Grafana/Tempo (~16 GiB Docker memory recommended)
	QF_DELIVERY_MODE=kafka QF_MLFLOW_TRACKING_URI=http://mlflow:5000 QF_OTEL_ENDPOINT=http://otel-collector:4317 $(FULL) up -d --wait
	@echo "Grafana http://127.0.0.1:3000  Prometheus http://127.0.0.1:9090  MLflow http://127.0.0.1:5000 (operator-only)"

seed-demo: ## Seed demo tenants/users/fixture model; import AI4I and train two models (needs fetch-data)
	@test -f data/raw/ai4i2020.csv || $(MAKE) fetch-data
	$(CORE) run --rm --no-deps -v "$(CURDIR)/data:/app/data:ro" -e QF_MIGRATION_DATABASE_URL="$(OWNER_URL)" \
	  jobs python -m demo.seed --with-data --csv /app/data/raw/ai4i2020.csv

demo-smoke: ## One complete non-destructive workflow against the running stack
	$(RUN) --network $(NET) -e QF_API_URL=http://api:8000 $(IMG) python -m demo.smoke

test: ## Fast local tests: unit/contract/ML/assistant scenarios + web unit tests (no network)
	$(RUN) $(IMG) python -m pytest tests/unit -q
	@if command -v npm >/dev/null; then cd apps/web && npx vitest run; fi

test-db: ## Start only PostgreSQL for database tests
	$(CORE) up -d --wait postgres

test-integration: test-db ## Database/API integration tests against real PostgreSQL + RLS
	$(RUNDB) $(IMG) python -m pytest tests/integration -q -p no:logging

test-streaming: ## Kafka delivery-semantics tests against a real broker
	$(STREAM) up -d --wait postgres kafka
	$(STREAM) up kafka-init
	$(RUNDB) $(IMG) python -m pytest tests/streaming -q -p no:logging

test-resilience: ## Explicit fault drills against the running streaming stack (kills/stops containers)
	bash tests/resilience/run_drills.sh

test-web: ## Web type-check and unit tests
	cd apps/web && npx tsc --noEmit && npx vitest run

e2e: ## Playwright browser journeys against the running stack
	cd apps/web && npx playwright test

lint: ## Ruff + mypy
	$(RUN) $(IMG) sh -c "ruff check . && ruff format --check . && mypy"

typecheck:
	$(RUN) $(IMG) mypy

scenarios: ## Regenerate and evaluate the assistant scenario suite
	$(RUN) $(IMG) sh -c "python -m qf_agent.scenarios.build_scenarios && python -m qf_agent.evaluation"

benchmark: ## Explicit measured workload (not a CI default). RATE=10 DURATION=60
	$(RUN) --network $(NET) -e QF_API_URL=http://api:8000 $(IMG) python -m tests.performance.load \
	  --rate $(or $(RATE),10) --duration $(or $(DURATION),60) --concurrency $(or $(CONCURRENCY),20)

backup: ## Logical backup of app + MLflow DBs and artifacts into backups/<ts>
	COMPOSE="$(CORE)" deploy/scripts/backup.sh

restore-check: ## Restore the newest backup into a disposable DB and reconcile
	deploy/scripts/restore-check.sh $(BACKUP)

demo-reset: ## Demo-only reset of the demo-plant tenant (requires CONFIRM=demo-plant)
	@test "$(CONFIRM)" = "demo-plant" || { echo "refusing: run 'make demo-reset CONFIRM=demo-plant'"; exit 2; }
	$(CORE) stop relay jobs
	-$(STREAM) stop scorer 2>/dev/null
	$(CORE) run --rm --no-deps -v "$(CURDIR)/data:/app/data:ro" -e QF_RESET_DATABASE_URL="postgresql+psycopg://postgres:$${QF_POSTGRES_PASSWORD:-postgres_local}@postgres:5432/qualityflow" \
	  -e QF_MIGRATION_DATABASE_URL="$(OWNER_URL)" jobs python -m demo.reset --tenant demo-plant --confirm-demo-reset demo-plant --with-data
	$(CORE) start relay jobs
	$(MAKE) demo-smoke

logs:
	$(FULL) logs -f --tail=100

ps:
	$(FULL) ps

stop: ## Stop all containers (volumes are kept)
	$(FULL) stop
