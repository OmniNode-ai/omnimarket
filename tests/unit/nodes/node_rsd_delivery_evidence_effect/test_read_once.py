# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Missing and empty readings have different meanings."""

from datetime import UTC, datetime

import pytest

from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_rsd_delivery_evidence import (
    EvidenceUnavailableError,
    read_once,
)

pytestmark = pytest.mark.unit


def test_source_exception_is_stamped_after_one_call_without_diagnostic_text() -> None:
    now = datetime(2026, 12, 31, tzinfo=UTC)
    events: list[str] = []

    def read() -> str:
        events.append("read")
        raise TimeoutError("private body")

    def clock() -> datetime:
        events.append("stamp")
        return now

    answer = read_once(clock, read)
    assert events == ["read", "stamp"]
    assert answer.at == now
    assert answer.value is None
    assert answer.error == "TimeoutError"
    assert "private body" not in answer.model_dump_json()


def test_keep_known_absence_distinct_from_no_evidence() -> None:
    def clock() -> datetime:
        return datetime(2026, 12, 31, tzinfo=UTC)

    def refused() -> tuple[str, ...]:
        raise EvidenceUnavailableError("wrong_gateway_number")

    assert read_once(clock, lambda: ()).value == ()
    assert read_once(clock, lambda: ()).error is None
    assert read_once(clock, lambda: None).error == "missing_result"
    assert read_once(clock, refused).error == "wrong_gateway_number"
