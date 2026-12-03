from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError

from tracelens.core.exceptions import BadRequestError
from tracelens.schemas.events import (
    EventBatchIn,
    EventIn,
    EventLevel,
    EventQueryParams,
    HttpMethod,
    StatusClass,
)
from tracelens.schemas.pagination import Cursor
from tracelens.schemas.services import ServiceCreate

BASE_EVENT = {
    "timestamp": "2026-09-26T10:00:00+02:00",
    "service": "checkout-api",
    "environment": "production",
    "message": "order placed",
}


def test_event_timestamp_is_normalised_to_utc() -> None:
    event = EventIn(**BASE_EVENT)
    assert event.timestamp == datetime(2026, 9, 26, 8, 0, tzinfo=timezone.utc)
    assert event.timestamp.tzinfo == timezone.utc


def test_naive_timestamp_is_rejected() -> None:
    with pytest.raises(ValidationError, match="timezone"):
        EventIn(**{**BASE_EVENT, "timestamp": "2026-09-26T10:00:00"})


def test_method_and_level_accept_lower_case() -> None:
    event = EventIn(**{**BASE_EVENT, "method": "post", "level": "error"})
    assert event.method is HttpMethod.POST
    assert event.level is EventLevel.ERROR


TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"
SPAN = "00f067aa0ba902b7"


def test_trace_context_fields_are_optional_and_lower_cased() -> None:
    assert EventIn(**BASE_EVENT).trace_id is None
    event = EventIn(**{**BASE_EVENT, "trace_id": TRACE.upper(), "span_id": SPAN.upper()})
    assert (event.trace_id, event.span_id) == (TRACE, SPAN)


def test_traceparent_is_parsed_into_trace_and_span_ids() -> None:
    event = EventIn(**{**BASE_EVENT, "traceparent": f"00-{TRACE}-{SPAN}-01"})
    assert (event.trace_id, event.span_id) == (TRACE, SPAN)
    # Input-only: it is not part of the stored/serialised representation.
    assert "traceparent" not in event.model_dump()


@pytest.mark.parametrize(
    "traceparent",
    [
        "not-a-traceparent",
        f"00-{TRACE}-{SPAN}",  # missing flags
        f"00-{'0' * 32}-{SPAN}-01",  # all-zero trace id is invalid per W3C
        f"00-{TRACE}-{'0' * 16}-01",
    ],
)
def test_malformed_traceparent_is_rejected(traceparent: str) -> None:
    with pytest.raises(ValidationError):
        EventIn(**{**BASE_EVENT, "traceparent": traceparent})


def test_traceparent_conflicting_with_explicit_ids_is_rejected() -> None:
    with pytest.raises(ValidationError, match="conflicts"):
        EventIn(**{**BASE_EVENT, "traceparent": f"00-{TRACE}-{SPAN}-01", "trace_id": "a" * 32})


@pytest.mark.parametrize("field, value", [("trace_id", "abc"), ("span_id", "x" * 16)])
def test_invalid_trace_ids_are_rejected(field: str, value: str) -> None:
    with pytest.raises(ValidationError):
        EventIn(**{**BASE_EVENT, field: value})


def test_level_defaults_to_info() -> None:
    assert EventIn(**BASE_EVENT).level is EventLevel.INFO


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("status_code", 99),
        ("status_code", 600),
        ("latency_ms", -1),
        ("service", "Checkout-API"),
        ("environment", "Prod"),
        ("message", ""),
        ("method", "TELEPORT"),
        ("level", "LOUD"),
    ],
)
def test_invalid_event_fields_are_rejected(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        EventIn(**{**BASE_EVENT, field: value})


def test_unknown_event_fields_are_rejected() -> None:
    with pytest.raises(ValidationError, match="extra"):
        EventIn(**{**BASE_EVENT, "latency": 12})


def test_batch_requires_at_least_one_event() -> None:
    with pytest.raises(ValidationError):
        EventBatchIn(events=[])


def test_service_name_pattern() -> None:
    assert ServiceCreate(name="checkout-api.v2_beta").name == "checkout-api.v2_beta"
    with pytest.raises(ValidationError):
        ServiceCreate(name="-leading-dash")
    with pytest.raises(ValidationError):
        ServiceCreate(name="has space")


def test_query_params_accept_from_and_to_aliases() -> None:
    params = EventQueryParams.model_validate(
        {"from": "2026-01-01T00:00:00Z", "to": "2026-01-02T00:00:00Z", "level": "warning"}
    )
    assert params.from_ts == datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert params.to_ts == datetime(2026, 1, 2, tzinfo=timezone.utc)
    assert params.level is EventLevel.WARNING


def test_query_params_reject_inverted_range() -> None:
    start = datetime(2026, 1, 2, tzinfo=timezone.utc)
    with pytest.raises(ValidationError, match="'from' must be earlier"):
        EventQueryParams(from_ts=start, to_ts=start - timedelta(hours=1))


def test_status_class_bounds() -> None:
    assert StatusClass.success.bounds == (200, 299)
    assert StatusClass.server_error.bounds == (500, 599)


def test_cursor_round_trip() -> None:
    cursor = Cursor(timestamp=datetime(2026, 9, 26, 8, 0, tzinfo=timezone.utc), id=uuid4())
    token = cursor.encode()
    assert "=" not in token  # URL-safe, unpadded
    assert Cursor.decode(token) == cursor


@pytest.mark.parametrize("token", ["", "not-base64!", "bm90IGpzb24", "eyJ0IjoiMjAyNiJ9"])
def test_invalid_cursor_raises_bad_request(token: str) -> None:
    with pytest.raises(BadRequestError, match="cursor"):
        Cursor.decode(token)
