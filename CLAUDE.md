# CLAUDE.md

Project instructions for Claude Code. Read `HANDOFF.md` for the full picture; this file is the
short version of how to get running and how to work here.

## What this is

TraceLens: a production-style observability platform (FastAPI + PostgreSQL + SQLAlchemy 2 +
Alembic + Prometheus/Grafana + OpenTelemetry + optional Redis). All eight planned milestones are
complete and pushed to https://github.com/sssamridhi/tracelens. The next work is in
`HANDOFF.md`, section "What can be done next".

## First-time setup on a new machine

Run the bootstrap script, which creates `.venv`, installs the package with dev extras and the
embedded test PostgreSQL, and runs the full test suite:

- Windows (PowerShell): `powershell -ExecutionPolicy Bypass -File scripts/setup.ps1`
- macOS / Linux: `bash scripts/setup.sh`

Requirements: Python 3.10 or newer on PATH (3.12 works too), git, internet for pip. Docker is
optional; nothing in the tests needs it. If the machine has Docker, `docker compose up --build`
starts the full stack (API on :8000, Grafana on :3000, Prometheus on :9090).

If the folder came from a USB stick, git may refuse with "dubious ownership": run
`git config --global --add safe.directory <this folder>` once, or copy the folder to the local disk first.

## Everyday commands (venv activated: `.venv\Scripts\activate` or `. .venv/bin/activate`)

```
pytest                                   # all tests (~2-3 min; starts an embedded PostgreSQL in .pgdata/)
pytest tests/unit                        # no database needed, seconds
ruff check . && ruff format --check . && mypy
uvicorn tracelens.main:app --reload      # needs TRACELENS_DATABASE_URL in .env (see .env.example)
alembic upgrade head                     # apply migrations to that database
make revision m="add thing"              # autogenerate a migration (needs a database)
python scripts/loadtest.py --help        # ingest load generator
```

Never run two `pytest` processes at the same time: they share the embedded database.

## How to work in this repo

- Explain what you will build, implement it, add tests, run `ruff check`, `ruff format --check`,
  `mypy` and `pytest`, then commit with a conventional message (`feat: ...`, `fix: ...`,
  `docs: ...`) and push. Check CI afterwards with `gh run list` / `gh run watch`.
- Do not document anything that does not exist. If something could not be verified (for
  example, a Docker stack on a machine without Docker), say so in the docs.
- Keep the layering: `api/` -> `services/` -> `repositories/` -> `db/`; `schemas/` and `core/`
  are shared. Routers never touch the session; repositories never raise HTTP errors.
- Schema changes only through Alembic migrations; a test fails if models and migrations drift.
- Background jobs are deterministic functions of a clock (`evaluate(now)`, `detect(now)`); tests
  pass fixed times. Use fixed past dates in tests (the suite uses 2026-06-01), never "today".
- Settings live in `src/tracelens/core/config.py` as `TRACELENS_*` environment variables; add
  new ones there with validation and document them in the README table and `.env.example`.
- Line length 100, ruff rule set and mypy strict are configured in `pyproject.toml`.
- mypy differences can appear only in CI: CI installs redis-py 8.2 (Python 3.11+); a 3.10
  virtualenv gets 8.1.

## Where things are

| Path | Contents |
| --- | --- |
| `src/tracelens/app.py` | `create_app()`; wiring of middleware, routers, scheduler, broadcaster |
| `src/tracelens/core/` | settings, logging, exceptions, API-key hashing, rate limiter |
| `src/tracelens/api/` | routers (`v1/`), auth, error envelope, middleware, WebSocket pump |
| `src/tracelens/services/` | ingestion, queries, metrics, alerting, anomalies, retention, scheduler |
| `src/tracelens/repositories/` | SQL via SQLAlchemy only |
| `src/tracelens/db/models/` | ORM models; `alembic/versions/` holds the migrations |
| `tests/unit`, `tests/integration` | no-DB and PostgreSQL tests; fixtures in `tests/conftest.py` |
| `docker/`, `docker-compose.yml` | local stack: Prometheus, Grafana dashboard, Tempo |
| `deploy/` | production Compose, nginx, ECS task definitions, RDS parameters, backup scripts |
| `docs/` | architecture, milestones, retention, runbook, capacity |
