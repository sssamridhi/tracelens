"""The deployment assets must stay consistent with the application's settings and image."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from tracelens.core.config import Settings

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"
SETTING_ENV_NAMES = {f"TRACELENS_{name.upper()}" for name in Settings.model_fields}
SECRET_ENV_NAMES = {"TRACELENS_DATABASE_URL", "TRACELENS_ADMIN_TOKEN"}


def load_prod_compose() -> dict:  # type: ignore[type-arg]
    text = (DEPLOY / "compose.prod.yml").read_text(encoding="utf-8")
    # Required-variable syntax (${VAR:?msg}) is Compose, not YAML; resolve it like Compose would.
    text = re.sub(r"\$\{([A-Z_]+):\?[^}]*\}", r"\1-value", text)
    text = re.sub(r"\$\{([A-Z_]+):-([^}]*)\}", r"\2", text)
    return yaml.safe_load(text)  # type: ignore[no-any-return]


def test_prod_compose_runs_migrations_once_and_jobs_in_one_worker() -> None:
    compose = load_prod_compose()
    services = compose["services"]
    assert set(services) >= {"migrate", "api", "worker", "redis", "nginx", "db"}
    assert services["migrate"]["command"] == ["alembic", "upgrade", "head"]
    assert services["api"]["depends_on"]["migrate"]["condition"] == "service_completed_successfully"
    assert services["api"]["environment"]["TRACELENS_ALERTING_ENABLED"] == "false"
    assert services["api"]["environment"]["TRACELENS_RETENTION_ENABLED"] == "false"
    assert services["worker"]["environment"]["TRACELENS_ALERTING_ENABLED"] == "true"
    assert services["worker"]["environment"]["TRACELENS_RETENTION_ENABLED"] == "true"
    assert services["worker"]["deploy"]["replicas"] == 1
    assert "ports" not in services["api"] and "ports" not in services["worker"]
    assert services["db"]["profiles"] == ["bundled-db"]  # external PostgreSQL by default


def test_prod_compose_has_no_default_secrets_and_valid_settings() -> None:
    raw = (DEPLOY / "compose.prod.yml").read_text(encoding="utf-8")
    for secret in SECRET_ENV_NAMES | {"POSTGRES_PASSWORD"}:
        assert re.search(rf"\$\{{{secret}:\?", raw), f"{secret} must be a required variable"
    compose = load_prod_compose()
    for name, service in compose["services"].items():
        for env_name in service.get("environment", {}):
            if env_name.startswith("TRACELENS_"):
                assert env_name in SETTING_ENV_NAMES, f"{name}: unknown setting {env_name}"
        if name in {"api", "worker"}:
            assert service["environment"]["TRACELENS_ENV"] == "production"
            assert service["read_only"] is True
            assert "healthcheck" in service and "limits" in service["deploy"]["resources"]
        assert service.get("restart", "no") in {"unless-stopped", "no"}
        assert service["logging"]["options"]["max-size"]


def test_nginx_proxies_websocket_upgrade_and_guards_metrics() -> None:
    conf = (DEPLOY / "nginx" / "tracelens.conf").read_text(encoding="utf-8")
    assert "proxy_set_header Upgrade $http_upgrade" in conf
    assert "server api:8000" in conf
    assert re.search(r"location = /metrics \{[^}]*deny all;", conf, re.S)
    limit = int(re.search(r"client_max_body_size (\d+)m", conf).group(1)) * 1024 * 1024  # type: ignore[union-attr]
    assert limit > Settings.model_fields["max_request_body_bytes"].default


@pytest.mark.parametrize("name", ["api", "worker", "migrate"])
def test_ecs_task_definitions_are_consistent(name: str) -> None:
    definition = json.loads((DEPLOY / "ecs" / f"{name}-task-definition.json").read_text())
    assert definition["family"] == f"tracelens-{name}"
    assert definition["requiresCompatibilities"] == ["FARGATE"]
    (container,) = definition["containerDefinitions"]
    env = {item["name"]: item["value"] for item in container["environment"]}
    secrets = {item["name"] for item in container["secrets"]}
    assert env["TRACELENS_ENV"] == "production"
    for env_name in env:
        assert env_name in SETTING_ENV_NAMES, f"{name}: unknown setting {env_name}"
    assert secrets >= SECRET_ENV_NAMES and not (SECRET_ENV_NAMES & env.keys())
    assert container["logConfiguration"]["logDriver"] == "awslogs"
    assert container["readonlyRootFilesystem"] is True
    if name == "migrate":
        assert container["command"] == ["alembic", "upgrade", "head"]
        assert env["TRACELENS_DB_STATEMENT_TIMEOUT_MS"] == "0"
    else:
        assert container["healthCheck"]["command"][0] == "CMD-SHELL"
        assert container["portMappings"][0]["containerPort"] == 8000
        assert env["TRACELENS_ALERTING_ENABLED"] == ("true" if name == "worker" else "false")
        assert env["TRACELENS_RETENTION_ENABLED"] == ("true" if name == "worker" else "false")


def test_rds_parameters_are_well_formed() -> None:
    params = json.loads((DEPLOY / "rds" / "parameters.json").read_text())
    names = [p["ParameterName"] for p in params]
    assert len(names) == len(set(names))
    for param in params:
        assert set(param) == {"ParameterName", "ParameterValue", "ApplyMethod"}
        assert param["ApplyMethod"] in {"immediate", "pending-reboot"}
    by_name = {p["ParameterName"]: p for p in params}
    assert by_name["rds.force_ssl"]["ParameterValue"] == "1"
    assert by_name["shared_preload_libraries"]["ApplyMethod"] == "pending-reboot"
    readme = (DEPLOY / "rds" / "README.md").read_text(encoding="utf-8")
    for name in names:
        assert f"`{name}`" in readme, f"{name} undocumented"


def working_bash() -> str | None:
    """A bash that actually runs. On Windows the ``bash`` on PATH may be the WSL stub."""
    candidates = [
        shutil.which("bash"),
        r"C:\Program Files\Git\bin\bash.exe",
        r"C:\Program Files\Git\usr\bin\bash.exe",
    ]
    for candidate in candidates:
        if not candidate or not Path(candidate).exists():
            continue
        try:
            probe = subprocess.run([candidate, "-c", "true"], capture_output=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if probe.returncode == 0:
            return candidate
    return None


@pytest.mark.parametrize("script", ["backup.sh", "restore.sh", "setup.sh"])
def test_shell_scripts_parse_and_fail_fast(script: str) -> None:
    path = (ROOT / "scripts" if script == "setup.sh" else DEPLOY / "scripts") / script
    text = path.read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash")
    assert "set -euo pipefail" in text
    bash = working_bash()
    if bash is None:
        pytest.skip("no working bash available")
    subprocess.run([bash, "-n", str(path)], check=True)
