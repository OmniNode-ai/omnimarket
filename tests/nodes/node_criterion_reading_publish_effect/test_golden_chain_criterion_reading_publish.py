# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28328: request and work-record rows in, the recorded-reading event or a typed refusal out."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import pytest

from omnimarket.models.criterion_reading import (
    ModelCriterionReadingPublishResult,
    ModelCriterionReadingRequest,
)
from omnimarket.nodes.node_criterion_reading_publish_effect.handlers.handler_criterion_reading_publish import (
    HandlerCriterionReadingPublish,
)
from omnimarket.nodes.node_criterion_reading_publish_effect.runtime_criterion_reading_publish import (
    record,
)

pytestmark = pytest.mark.unit

HASH = "a" * 64
LANE = "q-second-worker"
CLAIM = f"2026-12-26T10:00:00Z | CLAIM | lane={LANE} | ticket=OMN-1 | run=run-1 | x"


class _Bus:
    def __init__(self) -> None:
        self.sent: list[tuple[str, bytes, bytes]] = []

    async def publish(self, topic: str, key: bytes, value: bytes) -> None:
        self.sent.append((topic, key, value))


class _Ledger:
    def __init__(self, *rows: str) -> None:
        self._rows = rows

    def rows(self, **_: Any) -> tuple[str, ...]:
        return self._rows

    def open_claims(self, **_: Any) -> tuple[str, ...]:
        return ()


def _request(**over: Any) -> ModelCriterionReadingRequest:
    body: dict[str, Any] = {
        "ticket_id": "OMN-1",
        "label": "AC4",
        "criterion_hash": HASH,
        "verdict": "met",
        "revisions": [{"repository": "omnimarket", "commit": "b" * 40}],
        "running_path": "node_x",
        "running_line": "node_x answered ok",
        "command": "onex run-node node_x",
        "expected": {"comparison": "contains", "value": "ok"},
        "read_at": "2026-12-26T12:00:00Z",
        "reader_lane": LANE,
        "reader_run": "run-1",
    }
    return ModelCriterionReadingRequest.model_validate({**body, **over})


async def _record(
    bus: _Bus, request: ModelCriterionReadingRequest, *rows: str
) -> ModelCriterionReadingPublishResult:
    handler = HandlerCriterionReadingPublish()
    return await record(request, _Ledger(*(rows or (CLAIM,))), bus, handler)


async def test_the_event_carries_the_reader_start_of_its_runs_claim() -> None:
    bus = _Bus()
    await _record(
        bus,
        _request(),
        CLAIM.replace("10:00:00", "11:00:00"),
        f"2026-12-26T09:00:00Z | MSG | from={LANE} | to=x | y",
        "2026-12-26T01:00:00Z | CLAIM | lane=someone-else | run=run-1 | z",
    )
    assert bus.sent[0][0] == "onex.evt.omnimarket.criterion-reading-recorded.v1"
    event = json.loads(bus.sent[0][2])
    assert event["reading"]["reader_started_at"].startswith("2026-12-26T11:00:00")
    assert UUID(event["correlation_id"])


@pytest.mark.parametrize(
    ("over", "rows", "reason"),
    [
        ({"running_line": ""}, (CLAIM,), "reading_incomplete"),
        ({}, ("2026-12-26T10:00:00Z | CLAIM | lane=other | z",), "reader_not_in"),
        ({"read_at": "2026-12-26T09:00:00Z"}, (CLAIM,), "reading_incomplete"),
    ],
)
async def test_an_incomplete_reading_is_refused_and_nothing_is_sent(
    over: dict[str, Any], rows: tuple[str, ...], reason: str
) -> None:
    bus = _Bus()
    result = await _record(bus, _request(**over), *rows)
    assert not result.published
    assert result.reason.startswith(reason)
    assert bus.sent == []


def test_a_request_cannot_state_when_the_reader_started() -> None:
    with pytest.raises(ValueError, match="reader_started_at"):
        _request(reader_started_at="2026-12-26T00:00:00Z")
