COMPOSE := docker compose -f deploy/compose/docker-compose.yml

.PHONY: help install lint typecheck test test-pg check up down logs demo data migrate clean

help:            ## Show targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-12s %s\n", $$1, $$2}'

install:         ## Install the workspace and dev tools (needs uv)
	uv sync

lint:            ## Ruff lint and format check
	uv run ruff check .
	uv run ruff format --check .

typecheck:       ## mypy (strict) over all packages
	uv run mypy

test:            ## Unit + end-to-end tests on SQLite
	uv run pytest -q

test-pg:         ## Same tests on PostgreSQL (set AGENTOS_TEST_DATABASE_URL)
	uv run pytest -q

check: lint typecheck test  ## Everything CI runs

up:              ## Build and start the Phase 0 stack
	$(COMPOSE) up -d --build
	@echo "Control plane http://localhost:8000/docs  Gateway http://localhost:8080/healthz  Grafana http://localhost:3000"

down:            ## Stop the stack (keeps volumes)
	$(COMPOSE) down

logs:            ## Follow service logs
	$(COMPOSE) logs -f gateway control-plane tool-documents tool-email

demo:            ## Run the Phase 0 demo against the running stack
	uv run python scripts/demo_phase0.py

data:            ## Regenerate the synthetic Project Aurora data set
	uv run python scripts/generate_aurora_data.py

migrate:         ## Apply migrations to AGENTOS_DATABASE_URL
	uv run alembic upgrade head

clean:           ## Remove caches and local artefacts
	rm -rf .pytest_cache .mypy_cache .ruff_cache .outbox
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
