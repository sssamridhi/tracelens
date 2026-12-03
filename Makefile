# Convenience targets. Assumes the virtualenv is activated (or use `python -m ...`).
.PHONY: install lint format typecheck test test-unit test-integration run up down logs migrate revision loadtest prod-config

install:
	pip install -e ".[dev]"

lint:
	ruff check .
	ruff format --check .

format:
	ruff format .
	ruff check --fix .

typecheck:
	mypy

test:
	pytest

test-unit:
	pytest tests/unit

test-integration:
	pytest tests/integration

run:
	uvicorn tracelens.main:app --reload --port 8000

up:
	docker compose up --build -d

down:
	docker compose down

logs:
	docker compose logs -f api

migrate:
	alembic upgrade head

# usage: make revision m="add widgets table"
revision:
	alembic revision --autogenerate -m "$(m)"
	ruff format alembic/versions
	ruff check --fix alembic/versions

# Ingest load test against a running API (see docs/capacity.md); pass ADMIN_TOKEN to use an API key.
loadtest:
	python scripts/loadtest.py --url $(or $(URL),http://127.0.0.1:8000) --concurrency $(or $(C),8) 	  --batch-size $(or $(B),100) --duration $(or $(D),20) $(if $(ADMIN_TOKEN),--admin-token $(ADMIN_TOKEN),)

# Validate the production Compose file (needs TRACELENS_IMAGE, TRACELENS_DATABASE_URL, TRACELENS_ADMIN_TOKEN).
prod-config:
	docker compose -f deploy/compose.prod.yml config -q
