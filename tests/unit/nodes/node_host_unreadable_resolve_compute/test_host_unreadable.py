# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Detector, actor and friction replay for the host-unreadable exception class (OMN-27076)."""

import pytest

from omnimarket.models.model_host_unreadable import (
    EnumUnreadableAction,
    EnumUnreadableCause,
    ModelHostUnreadableRequest,
    ModelHostUnreadableRow,
)
from omnimarket.nodes.node_host_unreadable_resolve_compute.handlers.handler_host_unreadable import (
    HandlerHostUnreadable,
    detect,
)

pytestmark = [pytest.mark.unit]


def test_host_unreadable_detector_classifies_recorded_causes(
    recorded: tuple[ModelHostUnreadableRow, ...],
) -> None:
    got = [(d.key, d.cause) for d in map(detect, recorded)]
    assert got == [
        ("h105", EnumUnreadableCause.NO_ROUTE),
        ("h105", EnumUnreadableCause.PROBE_UNREAD),
        ("h101", EnumUnreadableCause.UNREAD),
    ]


def test_host_unreadable_detector_reads_answering_path(
    recorded: tuple[ModelHostUnreadableRow, ...], control: ModelHostUnreadableRow
) -> None:
    assert detect(recorded[0]).answered_path == "omnibook.local"
    assert detect(recorded[0]).target == "omnibook"
    assert detect(control).answered_path is None


def test_host_unreadable_detector_unclassified_without_cause() -> None:
    row = ModelHostUnreadableRow(row_id="x", key="h1", evidence="pool read UNREADABLE")
    assert detect(row).cause is EnumUnreadableCause.UNCLASSIFIED


def _run(
    rows: tuple[ModelHostUnreadableRow, ...], retries: dict[str, int] | None = None
) -> list[EnumUnreadableAction]:
    out = HandlerHostUnreadable().handle(
        ModelHostUnreadableRequest(rows=rows, max_retries=3, retries_done=retries or {})
    )
    return [r.action for r in out.resolutions]


def test_host_unreadable_actor_records_path_retries_and_never_blames_memory(
    recorded: tuple[ModelHostUnreadableRow, ...],
) -> None:
    out = HandlerHostUnreadable().handle(
        ModelHostUnreadableRequest(rows=recorded, max_retries=3)
    )
    assert [r.action for r in out.resolutions] == [
        EnumUnreadableAction.RECORD_PATH,
        EnumUnreadableAction.RETRY_READ,
        EnumUnreadableAction.RETRY_READ,
    ]
    assert all(r.resolved_in_code for r in out.resolutions)
    assert "omnibook.local" in out.resolutions[0].proposal
    for r in out.resolutions:
        assert "free " not in r.proposal.lower()
        assert (
            "memory pressure" not in r.proposal.lower()
            or "not memory" in r.proposal.lower()
        )


def test_host_unreadable_actor_queues_spent_retries(
    recorded: tuple[ModelHostUnreadableRow, ...],
) -> None:
    got = _run(recorded[1:2], {recorded[1].row_id: 3})
    assert got == [EnumUnreadableAction.QUEUE_FOR_OPERATOR]


def test_host_unreadable_replay_recorded_rows_resolve_and_control_stays_queued(
    recorded: tuple[ModelHostUnreadableRow, ...], control: ModelHostUnreadableRow
) -> None:
    out = HandlerHostUnreadable().handle(
        ModelHostUnreadableRequest(rows=(*recorded, control), max_retries=3)
    )
    resolved = [r.resolved_in_code for r in out.resolutions]
    assert resolved == [True, True, True, False]
    assert out.resolutions[-1].action is EnumUnreadableAction.QUEUE_FOR_OPERATOR
