PYTHON := .venv/bin/python
PIP := .venv/bin/pip
PYTEST := .venv/bin/pytest
UVICORN := .venv/bin/uvicorn
DEV_COMPOSE = PYTHONPATH=src $(PYTHON) -m tallybadger.dev_compose
# Resolved TallyBadger setting (env var, then .env, then default), e.g. $(call SETTING,port)
SETTING = $(shell PYTHONPATH=src $(PYTHON) -c "from tallybadger.core.config import Settings; print(Settings().$(1))")

.PHONY: help venv install test test-unit test-integration run start up down restart restart-wait status logs frontend-install frontend-dev frontend-test db-up db-down db-wait db-migrate db-migrate-local dbempty dbclean backup-restore-drill-help

help:
	@echo "Available targets:"
	@echo "  make venv      Create local virtualenv"
	@echo "  make install   Install project + dev dependencies"
	@echo "  make test      Run all pytest tests (db-up, migrate, then unit + integration); report: test-results/pytest.html"
	@echo "  make test-unit Run pytest excluding integration (no DB required); same report paths"
	@echo "  make test-integration  Run only integration tests; same report paths"
	@echo "  make start / make run  Alias for make up"
	@echo "  make up        Start DB + API + frontend in background via tbad"
	@echo "  make down      Stop DB + API + frontend via tbad"
	@echo "  make restart       Restart DB + API + frontend via tbad"
	@echo "  make restart-wait  Restart, then wait until API /health responds"
	@echo "  make status        Show DB + API + frontend status via tbad"
	@echo "  make logs      Show API + frontend logs via tbad"
	@echo "  make frontend-install  Install frontend dependencies"
	@echo "  make frontend-dev      Run Vite on 127.0.0.1 at TALLYBADGER_BASE_PORT (default 9080)"
	@echo "  make frontend-test     Run frontend Vitest suite"
	@echo "  make db-up     Start Postgres via Docker Compose"
	@echo "  make db-down   Stop Docker Compose services"
	@echo "  make db-wait   Wait for Postgres readiness"
	@echo "  make db-migrate Apply SQL migrations to configured DB"
	@echo "  make dbempty   Recreate local DB volume and apply schema migrations only (dev only)"
	@echo "  make dbclean   Restore newest examples/tallybadger-complete-*.tar.gz via tbload (API must be running)"

venv:
	python -m venv .venv

install:
	$(PIP) install -e ".[dev]"

test: db-migrate-local
	TALLYBADGER_TEST_DATABASE_URL=$${TALLYBADGER_TEST_DATABASE_URL:-$(call SETTING,database_url)} $(PYTEST) --junitxml=test-results/pytest.xml --html=test-results/pytest.html --self-contained-html

test-unit:
	$(PYTEST) -m "not integration" --junitxml=test-results/pytest.xml --html=test-results/pytest.html --self-contained-html

test-integration:
	TALLYBADGER_TEST_DATABASE_URL=$${TALLYBADGER_TEST_DATABASE_URL:-$(call SETTING,database_url)} $(PYTEST) -m integration --junitxml=test-results/pytest.xml --html=test-results/pytest.html --self-contained-html

run: up
start: up

up: db-migrate-local
	PYTHONPATH=src $(PYTHON) -m tallybadger.tbad up

down:
	PYTHONPATH=src $(PYTHON) -m tallybadger.tbad down

restart:
	PYTHONPATH=src $(PYTHON) -m tallybadger.tbad restart

restart-wait: restart
	@echo "Waiting for API health..."
	@port=$(call SETTING,port); \
	for i in $$(seq 1 30); do \
		if curl -fsS "http://127.0.0.1:$$port/health" >/dev/null 2>&1; then \
			echo "API is ready (http://127.0.0.1:$$port/health)."; \
			exit 0; \
		fi; \
		sleep 1; \
	done; \
	echo "Timed out waiting for API health at http://127.0.0.1:$$port/health."; \
	exit 1

ship-prepare:
	$(MAKE) restart-wait dbclean
	$(MAKE) restart

status:
	PYTHONPATH=src $(PYTHON) -m tallybadger.tbad status

logs:
	PYTHONPATH=src $(PYTHON) -m tallybadger.tbad logs

frontend-install:
	npm --prefix frontend install

frontend-dev:
	npm --prefix frontend run dev

frontend-test:
	npm --prefix frontend test
	$(PYTHON) scripts/junit_to_html.py --xml test-results/frontend-vitest.xml --html test-results/frontend-vitest.html --title "TallyBadger Frontend Tests"

db-up:
	$(DEV_COMPOSE) up -d db

db-down:
	$(DEV_COMPOSE) down

db-wait:
	@echo "Waiting for Postgres to accept connections..."
	@for i in $$(seq 1 30); do \
		if $(DEV_COMPOSE) exec -T db pg_isready -U tallybadger -d tallybadger >/dev/null 2>&1; then \
			echo "Postgres is ready."; \
			exit 0; \
		fi; \
		sleep 1; \
	done; \
	echo "Timed out waiting for Postgres readiness."; \
	exit 1

db-migrate-local: db-up db-wait
	PYTHONPATH=src $(PYTHON) -m tallybadger.db_migrations

db-migrate:
	PYTHONPATH=src $(PYTHON) -m tallybadger.db_migrations

dbempty:
	$(DEV_COMPOSE) down -v
	$(DEV_COMPOSE) up -d db
	$(MAKE) db-wait
	PYTHONPATH=src $(PYTHON) -m tallybadger.db_migrations

dbclean:
	@bkp=$$(ls -t examples/tallybadger-complete-*.tar.gz 2>/dev/null | head -n 1); \
	if [ -z "$$bkp" ]; then \
		echo "No examples/tallybadger-complete-*.tar.gz found. Export a complete snapshot into examples/ first."; \
		exit 1; \
	fi; \
	scripts/tbload --mode erase-reload --port $(call SETTING,port) -i "$$bkp"

backup-restore-drill-help:
	@echo "Application snapshot restore drill: see README \"Application snapshot (ZIP)\"."
	@echo "Format reference: docs/backup-snapshot-format.md"
