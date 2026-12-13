# Compose reads .env from the compose file's directory by default; use the repo-root one.
COMPOSE := docker compose -f deploy/compose/docker-compose.yml $(if $(wildcard .env),--env-file .env,)

.PHONY: help install lint typecheck test test-pg test-slow check up down logs demo demo0 demo2 demo3 demo4 demo5 workloads docs docs-serve deploy-check up-gvisor notifications redteam evals restart-worker console agent token anchor verify-anchors data migrate clean

help:            ## Show targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-12s %s\n", $$1, $$2}'

install:         ## Install the workspace and dev tools (needs uv)
	uv sync

lint:            ## Ruff lint and format check
	uv run ruff check .
	uv run ruff format --check .

typecheck:       ## mypy (strict) over all packages
	uv run mypy

test:            ## Unit + end-to-end tests on SQLite (Temporal tests need TEMPORAL_CLI_PATH or `temporal` on PATH)
	uv run pytest -q

test-pg:         ## Same tests on PostgreSQL (set INTERLOCK_TEST_DATABASE_URL)
	uv run pytest -q

test-slow:       ## Tests with every commit delayed up to 60 ms, as on a busy CI runner
	INTERLOCK_TEST_SLOW_COMMITS=1 uv run pytest -q

check: lint typecheck test  ## Everything CI runs

up:              ## Build the image once, then start the stack
	$(COMPOSE) build migrate
	$(COMPOSE) up -d
	@echo "Console http://localhost:5173  Control plane http://localhost:8000/docs  Temporal UI http://localhost:8233  Grafana http://localhost:3000"
	@echo "Sign in with: -H 'Authorization: Bearer dev-pm'   (see .env.example for the other dev keys)"

up-gvisor:       ## Same stack, with the code, sql, worker and agent containers under gVisor (Linux, runsc)
	$(COMPOSE) -f deploy/compose/docker-compose.gvisor.yml build migrate
	$(COMPOSE) -f deploy/compose/docker-compose.gvisor.yml up -d

down:            ## Stop the stack (keeps volumes)
	$(COMPOSE) down

logs:            ## Follow service logs
	$(COMPOSE) logs -f gateway control-plane worker tool-documents tool-email tool-sql

demo:            ## Phase 1 demo: the LLM agent, three people, one gateway (stack must be up)
	uv run python scripts/demo_phase1.py

demo2:           ## Phase 2 demo: durable run, worker killed mid-run, approval, exactly one email
	INTERLOCK_COMPOSE="$(COMPOSE)" uv run python scripts/demo_phase2.py

demo3:           ## Phase 3 demo: specialist agents, memory review, delegation of authority
	uv run python scripts/demo_phase3.py

demo4:           ## Phase 4 demo: sandboxed code, a hijacked run stopped, notifications, evals
	INTERLOCK_COMPOSE="$(COMPOSE)" uv run python scripts/demo_phase4.py

workloads:       ## Start the two example workloads and apply their manifests (stack must be up)
	$(COMPOSE) --profile workloads build bids
	$(COMPOSE) --profile workloads up -d bids repo
	uv run interlock-admin apply workloads/bid-intelligence/workload.yaml --control-plane http://localhost:8000 --token dev-admin
	uv run interlock-admin apply workloads/coding-factory/workload.yaml --control-plane http://localhost:8000 --token dev-admin

demo5:           ## v1.0 demo: two outside workloads run on Interlock unchanged (after make workloads)
	uv run python scripts/demo_phase5.py

docs:            ## Build the documentation site into site/ (strict: broken links fail)
	NO_MKDOCS_2_WARNING=1 uv run --group docs mkdocs build --strict

docs-serve:      ## Serve the documentation site on http://localhost:8001 with live reload
	NO_MKDOCS_2_WARNING=1 uv run --group docs mkdocs serve -a localhost:8001

deploy-check:    ## Terraform fmt/validate/test (mocked AWS) and helm lint/template (needs terraform and helm)
	cd deploy/terraform/aws && terraform fmt -check -recursive && terraform init -backend=false -input=false >/dev/null && terraform validate && terraform test
	helm lint --strict --kube-version 1.31.0 deploy/helm/interlock -f deploy/helm/interlock/ci/trial-values.yaml
	helm lint --strict --kube-version 1.31.0 deploy/helm/interlock -f deploy/helm/interlock/ci/production-values.yaml
	helm template t deploy/helm/interlock --kube-version 1.31.0 -f deploy/helm/interlock/ci/trial-values.yaml >/dev/null
	uv run pytest -q tests/test_deploy.py

redteam:         ## Run the red-team catalogue (OWASP ASI01 to ASI10) and write a report
	uv run python scripts/redteam.py --require-all --report redteam-report.md

evals:           ## Grade the status assessment against the synthetic data (stack must be up)
	uv run python scripts/run_evals.py --out eval-report.json

notifications:   ## Show the notifications the stack has sent (outbox mode)
	$(COMPOSE) exec control-plane sh -c 'cat /app/.notifications/notifications.jsonl 2>/dev/null || echo none yet'

restart-worker:  ## Kill the Temporal worker (SIGKILL) and start it again
	$(COMPOSE) kill -s SIGKILL worker
	$(COMPOSE) up -d worker

console:         ## Run the console in dev mode on http://localhost:5173 (needs Node 22)
	cd console && npm install && npm run dev

demo0:           ## Phase 0 demo: scripted naive agent
	uv run python scripts/demo_phase0.py

agent:           ## Run the reference agent inside the isolated agents network (KEY=dev-field ...)
	KEY=$(or $(KEY),dev-pm) $(COMPOSE) --profile agent run --rm agent

token:           ## Get a Keycloak access token for USER (default pm.aurora), password dev-password
	@curl -s -d grant_type=password -d client_id=interlock-cli -d username=$(or $(USER_NAME),pm.aurora) \
	  -d password=dev-password http://localhost:8081/realms/interlock/protocol/openid-connect/token \
	  | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])'

anchor:          ## Sign the current head of the audit chain (stored in the anchors volume)
	$(COMPOSE) exec control-plane interlock-admin anchor

verify-anchors:  ## Check every anchor against the ledger
	$(COMPOSE) exec control-plane interlock-admin verify-anchors

data:            ## Regenerate the synthetic Project Aurora data set
	uv run python scripts/generate_aurora_data.py

migrate:         ## Apply migrations to INTERLOCK_DATABASE_URL
	uv run alembic upgrade head

clean:           ## Remove caches and local artefacts
	rm -rf .pytest_cache .mypy_cache .ruff_cache .outbox console/dist site deploy/terraform/aws/.terraform
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
