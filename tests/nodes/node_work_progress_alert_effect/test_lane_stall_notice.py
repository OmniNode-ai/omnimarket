# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19998: a lane stall event becomes one ledger MSG to the orchestrator."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.models.work_ledger_append import ModelWorkLedgerAppendRequest
from omnimarket.nodes.node_work_progress_alert_effect.handlers.handler_lane_stall_notice import (
    HandlerLaneStallNotice,
)
from omnimarket.nodes.node_work_progress_alert_effect.models import (
    EnumLaneStallOutcome,
    ModelLaneStallDetected,
)
from tests.nodes.node_work_progress_alert_effect.support import Publisher

TOPIC = "onex.evt.omnimarket.lane-stall-detected.v1"
APPEND = "onex.cmd.omnimarket.work-ledger-append-requested.v1"
CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_work_progress_alert_effect/contract.yaml"
)


def _event(**over: object) -> ModelLaneStallDetected:
    fields: dict[str, object] = {
        "lane": "q-example-1a2b",
        "ticket": "OMN-19998",
        "host": "h051",
        "minutes_silent": 47,
        "newest_row_text": "claimed the worktree | then went quiet",
        "newest_row_at": datetime(2026, 12, 2, 18, 10, 5, tzinfo=UTC),
    }
    fields.update(over)
    return ModelLaneStallDetected(**fields)  # type: ignore[arg-type]


def test_a_stall_event_yields_one_msg_row_to_the_orchestrator() -> None:
    publisher = Publisher()
    result = HandlerLaneStallNotice(event_publisher=publisher).handle(_event())
    assert result.outcome is EnumLaneStallOutcome.NOTICED
    assert [topic for topic, _ in publisher.calls] == [APPEND]
    request = ModelWorkLedgerAppendRequest.model_validate(publisher.calls[0][1])
    cells = request.rows.split(" | ")
    assert "\n" not in request.rows
    assert cells[0] == "2026-12-02T18:10:05Z"
    assert cells[1] == "MSG"
    assert "to=orchestrator-31d9-swarm" in cells
    assert "ticket=OMN-19998" in cells
    assert "stalled-lane=q-example-1a2b" in cells
    assert "host=h051" in cells
    assert "minutes-silent=47" in cells
    assert f"req={request.request_id}" in cells
    # The text is the row's own last cell, with the pipe inside the newest row text removed.
    assert cells[-1].startswith("Lane q-example-1a2b silent 47 minutes on h051")
    assert "claimed the worktree   then went quiet" not in cells[-1]
    assert "claimed the worktree then went quiet" in cells[-1]


def test_a_redelivered_stall_appends_nothing_twice() -> None:
    publisher = Publisher()
    handler = HandlerLaneStallNotice(event_publisher=publisher)
    first = handler.handle(_event())
    again = handler.handle(_event(minutes_silent=52))
    assert first.outcome is EnumLaneStallOutcome.NOTICED
    assert again.outcome is EnumLaneStallOutcome.DUPLICATE
    assert again.request_id == first.request_id
    assert len(publisher.calls) == 1


def test_a_lane_that_wrote_again_and_stalled_again_is_a_new_stall() -> None:
    publisher = Publisher()
    handler = HandlerLaneStallNotice(event_publisher=publisher)
    handler.handle(_event())
    later = handler.handle(
        _event(newest_row_at=datetime(2026, 12, 2, 19, 0, 0, tzinfo=UTC))
    )
    assert later.outcome is EnumLaneStallOutcome.NOTICED
    assert len(publisher.calls) == 2


def test_a_publish_failure_is_named_and_the_stall_stays_open() -> None:
    def refuse(topic: str, payload: bytes) -> None:
        raise RuntimeError("broker refused")

    handler = HandlerLaneStallNotice(event_publisher=refuse)
    result = handler.handle(_event())
    assert result.outcome is EnumLaneStallOutcome.PUBLISH_FAILED
    assert result.error == "RuntimeError: broker refused"
    publisher = Publisher()
    retry = HandlerLaneStallNotice(event_publisher=publisher).handle(_event())
    assert retry.outcome is EnumLaneStallOutcome.NOTICED


def test_no_publisher_is_refused_not_silent() -> None:
    result = HandlerLaneStallNotice().handle(_event())
    assert result.outcome is EnumLaneStallOutcome.PUBLISH_FAILED
    assert result.error is not None


@pytest.mark.parametrize(
    "over",
    [
        {"minutes_silent": -1},
        {"lane": ""},
        {"ticket": "OMN 19998 | x"},
        {"newest_row_at": datetime(2026, 12, 2, 18, 10, 5)},
        {"unexpected": "x"},
    ],
)
def test_an_event_that_breaks_the_typed_model_is_refused(
    over: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        _event(**over)


def test_the_contract_declares_the_topic_the_route_and_the_producer() -> None:
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert TOPIC in contract["event_bus"]["subscribe_topics"]
    assert APPEND in contract["event_bus"]["publish_topics"]
    assert TOPIC in {t["topic"] for t in contract["externally_produced_topics"]}
    routes = {h["operation"]: h for h in contract["handler_routing"]["handlers"]}
    assert routes["lane_stall_notice"]["topic"] == TOPIC
    assert (
        routes["lane_stall_notice"]["event_model"]["name"] == "ModelLaneStallDetected"
    )
