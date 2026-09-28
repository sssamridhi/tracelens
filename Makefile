# Convenience targets. Assumes the virtualenv is activated (or use `python -m ...`).
.PHONY: install lint format typecheck test test-unit test-integration run up down logs migrate revision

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
