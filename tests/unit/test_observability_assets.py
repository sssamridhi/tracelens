"""The committed Prometheus/Grafana provisioning must match the code that serves it."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml
from prometheus_client import CollectorRegistry

from tracelens.observability.metrics import Metrics

ROOT = Path(__file__).resolve().parents[2]
DOCKER = ROOT / "docker"
DASHBOARD = DOCKER / "grafana" / "dashboards" / "tracelens-overview.json"
DATASOURCE_UID = "prometheus"
_SUFFIXES = ("_bucket", "_count", "_sum", "_total", "_created", "_info")


def load_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_prometheus_scrapes_the_api_metrics_endpoint() -> None:
    config = load_yaml(DOCKER / "prometheus" / "prometheus.yml")
    jobs = {job["job_name"]: job for job in config["scrape_configs"]}
    api = jobs["tracelens-api"]
    assert api["metrics_path"] == "/metrics"
    assert api["static_configs"][0]["targets"] == ["api:8000"]


def test_grafana_datasources_point_at_prometheus_and_tempo_services() -> None:
    config = load_yaml(DOCKER / "grafana" / "provisioning" / "datasources" / "prometheus.yml")
    by_uid = {ds["uid"]: ds for ds in config["datasources"]}
    assert set(by_uid) == {DATASOURCE_UID, "tempo"}

    prometheus = by_uid[DATASOURCE_UID]
    assert prometheus["type"] == "prometheus"
    assert prometheus["url"] == "http://prometheus:9090"
    assert prometheus["isDefault"] is True

    tempo = by_uid["tempo"]
    assert tempo["type"] == "tempo"
    assert tempo["url"] == "http://tempo:3200"
    assert tempo.get("isDefault", False) is False


def test_tempo_listens_where_the_api_and_grafana_expect() -> None:
    tempo = load_yaml(DOCKER / "tempo" / "tempo.yml")
    assert tempo["server"]["http_listen_port"] == 3200
    protocols = tempo["distributor"]["receivers"]["otlp"]["protocols"]
    assert protocols["http"]["endpoint"].endswith(":4318")

    compose = load_yaml(ROOT / "docker-compose.yml")
    api_env = compose["services"]["api"]["environment"]
    assert api_env["TRACELENS_OTEL_ENABLED"] == "true"
    assert api_env["TRACELENS_OTEL_EXPORTER_OTLP_ENDPOINT"] == "http://tempo:4318/v1/traces"
    assert "tempo" in compose["services"]["api"]["depends_on"]
    assert "tempo" in compose["services"]["grafana"]["depends_on"]


def test_dashboard_provider_path_matches_compose_mount() -> None:
    provider = load_yaml(DOCKER / "grafana" / "provisioning" / "dashboards" / "dashboards.yml")
    path = provider["providers"][0]["options"]["path"]
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert f"./docker/grafana/dashboards:{path}:ro" in compose


def _panels(dashboard: dict[str, Any]) -> list[dict[str, Any]]:
    panels: list[dict[str, Any]] = []
    for panel in dashboard["panels"]:
        panels.append(panel)
        panels.extend(panel.get("panels", []))
    return panels


def test_dashboard_is_well_formed_and_uses_the_provisioned_datasource() -> None:
    dashboard = json.loads(DASHBOARD.read_text(encoding="utf-8"))
    assert dashboard["uid"] == "tracelens-overview"
    panels = _panels(dashboard)
    ids = [panel["id"] for panel in panels]
    assert len(ids) == len(set(ids))
    for panel in panels:
        if panel["type"] == "row":
            continue
        assert panel["datasource"]["uid"] == DATASOURCE_UID, panel["title"]
        assert panel["targets"], panel["title"]
        for target in panel["targets"]:
            assert target["datasource"]["uid"] == DATASOURCE_UID
    for variable in dashboard["templating"]["list"]:
        assert variable["datasource"]["uid"] == DATASOURCE_UID


def test_every_dashboard_query_references_metrics_the_app_exposes() -> None:
    """Catches dashboards drifting away from the instrumentation."""
    known = Metrics(version="test", registry=CollectorRegistry()).family_names()
    known.add("tracelens_db_pool_connections")  # registered when an engine is attached
    dashboard = json.loads(DASHBOARD.read_text(encoding="utf-8"))
    expressions = [
        target["expr"] for panel in _panels(dashboard) for target in panel.get("targets", [])
    ] + [variable["definition"] for variable in dashboard["templating"]["list"]]

    for expr in expressions:
        for name in re.findall(r"\btracelens_[a-z0-9_]+", expr):
            base = name
            for suffix in _SUFFIXES:
                if base.endswith(suffix):
                    base = base[: -len(suffix)]
                    break
            assert base in known, f"{name} in {expr!r} is not a family the app exposes"
