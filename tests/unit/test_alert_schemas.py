from __future__ import annotations

import pytest
from pydantic import ValidationError

from tracelens.schemas.alerts import AlertMetric, AlertRuleCreate, AlertRuleUpdate

BASE = {"name": "r", "metric": "error_rate", "threshold": 0.1}


def test_rule_defaults() -> None:
    rule = AlertRuleCreate(**BASE)
    assert rule.metric is AlertMetric.error_rate
    assert (rule.window_minutes, rule.for_minutes, rule.min_samples) == (5, 0, 1)
    assert rule.enabled is True
    assert rule.service is None and rule.webhook_url is None


def test_error_rate_threshold_is_a_ratio() -> None:
    with pytest.raises(ValidationError, match="between 0 and 1"):
        AlertRuleCreate(**{**BASE, "threshold": 5})
    assert AlertRuleCreate(**{**BASE, "metric": "p95_latency_ms", "threshold": 5}).threshold == 5


@pytest.mark.parametrize(
    "field, value",
    [
        ("threshold", -1),
        ("window_minutes", 0),
        ("window_minutes", 1441),
        ("for_minutes", -1),
        ("min_samples", 0),
        ("service", "Bad Name"),
        ("webhook_url", "ftp://example.com/hook"),
        ("webhook_url", "not a url"),
        ("metric", "p50"),
        ("bogus", 1),
    ],
)
def test_invalid_rule_fields_are_rejected(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        AlertRuleCreate(**{**BASE, field: value})


def test_webhook_url_is_normalised_to_a_string() -> None:
    rule = AlertRuleCreate(**{**BASE, "webhook_url": "https://hooks.example.com/abc"})
    assert rule.webhook_url_str == "https://hooks.example.com/abc"


def test_update_requires_at_least_one_field_and_reports_only_sent_ones() -> None:
    with pytest.raises(ValidationError, match="at least one field"):
        AlertRuleUpdate()
    update = AlertRuleUpdate(enabled=False, webhook_url=None)
    assert update.changes() == {"enabled": False, "webhook_url": None}
    assert AlertRuleUpdate(webhook_url="http://h.example/x").changes() == {
        "webhook_url": "http://h.example/x"
    }
