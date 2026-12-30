# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A canonical clone refused for local work gets one owner dispatch per redispatch window (OMN-26322).

The handler is built by ``build_handler`` on the node's own contract, so the conditions, the two bounds and the
once-per-window declaration under test are the shipped ones. The owner dispatch is the MSG row to the lane the
alarm owner responder names.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryStep,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay
from omnimarket.nodes.node_lab_alarm_deliver_effect.protocols import (
    LedgerAppendError,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.runtime_lab_alarm_deliver import (
    build_handler,
)

pytestmark = pytest.mark.unit

_NODE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_lab_alarm_deliver_effect"
)
_CONDITION = "clone_local_work_refused"
_SUBJECT = "/example/registry/example_clone"
_START = datetime(2026, 11, 12, 6, 0, tzinfo=UTC)
_HOUR = 60


class _Run:
    def __init__(
        self, *, interval: int | None = None, state: dict[str, Any] | None = None
    ) -> None:
        overlay = ModelDeliveryOverlay.model_validate(
            yaml.safe_load((_NODE / "overlay.example.yaml").read_text(encoding="utf-8"))
        ).model_copy(update={"repeat_interval_minutes": interval})
        self.now = _START
        self.handler = build_handler(overlay, clock=lambda: self.now)
        if state is not None:
            self.handler._state.save(state)

    @property
    def channel(self) -> Any:
        return self.handler._channel

    @property
    def ledger(self) -> Any:
        return self.handler._ledger

    def owner_rows(self) -> list[str]:
        return [row for _, row in self.ledger.rows if " | MSG | " in row]

    def tick(
        self,
        minutes: int,
        *,
        outcome: EnumDeliveryCondition = EnumDeliveryCondition.ALARM,
        cleared: tuple[str, ...] = (),
        scopes: tuple[str, ...] = (),
    ) -> ModelLabAlarmDeliveryResult:
        self.now = _START + timedelta(minutes=minutes)
        alarms = (
            (ModelLabAlarm(condition=_CONDITION, subject=_SUBJECT, detail="3 edits"),)
            if outcome is EnumDeliveryCondition.ALARM and not cleared and not scopes
            else ()
        )
        return self.handler.handle(
            ModelLabAlarmDeliveryRequest(
                correlation_id="c-1",
                condition=_CONDITION,
                outcome=outcome,
                alarms=alarms,
                cleared_subjects=cleared,
                cleared_scopes=scopes,
                evidence="1 clone(s) hold local work",
            )
        )


def test_clone_owner_is_not_dispatched_before_the_declared_hours() -> None:
    run = _Run()
    run.tick(0)
    run.tick(_HOUR - 1)
    assert run.owner_rows() == []


def test_clone_owner_is_dispatched_once_on_a_suppressed_tick() -> None:
    run = _Run()
    run.tick(0)
    result = run.tick(_HOUR)
    assert [d.channel for d in result.deliveries] == [EnumDeliveryStep.SUPPRESSED]
    assert [d.owner for d in result.deliveries] == [EnumDeliveryStep.DELIVERED]
    for minutes in range(_HOUR + 3, 24 * _HOUR, 97):
        run.tick(minutes)
    run.tick(25 * _HOUR - 1)
    assert len(run.owner_rows()) == 1
    assert len(run.channel.posts) == 1
    # The row goes to the lane the alarm post already named.
    owner = run.channel.posts[0][1].split("; owner ")[1].split()[0]
    assert owner.startswith("stall-clone-local-work-refused-")
    assert f"| to={owner} |" in run.owner_rows()[0]


def test_clone_owner_is_dispatched_again_only_after_the_redispatch_window() -> None:
    run = _Run()
    run.tick(0)
    run.tick(_HOUR)
    run.tick(25 * _HOUR - 1)
    assert len(run.owner_rows()) == 1
    run.tick(25 * _HOUR)
    assert len(run.owner_rows()) == 2


def test_clone_owner_is_not_dispatched_again_by_a_repeat_post() -> None:
    run = _Run(interval=_HOUR)
    for hour in range(24):
        run.tick(hour * _HOUR)
    assert len(run.channel.posts) > 1
    assert len(run.owner_rows()) == 1


def test_clone_owner_is_dispatched_for_an_episode_already_open() -> None:
    opened = (_START - timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    run = _Run(state={"active": {f"{_CONDITION}:{_SUBJECT}": opened}})
    run.tick(0)
    assert run.channel.posts == []
    assert len(run.owner_rows()) == 1


def test_clone_owner_is_dispatched_when_the_post_is_refused_every_tick() -> None:
    run = _Run()
    run.channel.refuse = "no destination"
    run.tick(0)
    run.tick(_HOUR - 1)
    assert run.owner_rows() == []
    run.tick(_HOUR)
    run.tick(_HOUR + 3)
    assert len(run.owner_rows()) == 1


def test_clone_owner_is_not_dispatched_again_after_an_ok_and_a_new_refusal() -> None:
    run = _Run()
    run.tick(0)
    run.tick(_HOUR)
    run.tick(_HOUR + 3, outcome=EnumDeliveryCondition.OK)
    run.tick(2 * _HOUR)
    run.tick(4 * _HOUR)
    assert len(run.owner_rows()) == 1


@pytest.mark.parametrize("refused", [None, "no destination"])
@pytest.mark.parametrize("ended_by", ["ok", "cleared_subject", "cleared_scope"])
def test_clone_owner_hours_start_over_when_the_refusal_ends(
    refused: str | None, ended_by: str
) -> None:
    run = _Run()
    run.channel.refuse = refused
    run.tick(0)
    if ended_by == "ok":
        run.tick(3, outcome=EnumDeliveryCondition.OK)
    elif ended_by == "cleared_subject":
        run.tick(3, cleared=(_SUBJECT,))
    else:
        run.tick(3, scopes=("/example/registry/",))
    run.tick(5 * _HOUR)
    assert run.owner_rows() == []
    run.tick(6 * _HOUR)
    assert len(run.owner_rows()) == 1


def test_clone_owner_row_the_ledger_refused_is_retried_and_lands_once() -> None:
    run = _Run()
    run.tick(0)
    run.ledger.refuse = "the bus did not answer"
    run.tick(_HOUR)
    run.tick(_HOUR + 3)
    assert run.owner_rows() == []
    run.ledger.refuse = None
    run.tick(_HOUR + 6)
    run.tick(_HOUR + 9)
    assert len(run.owner_rows()) == 1


def test_clone_owner_hours_count_from_first_seen_when_the_post_lands_late() -> None:
    run = _Run()
    run.channel.refuse = "no destination"
    run.tick(0)
    run.channel.refuse = None
    run.tick(_HOUR - 10)
    run.tick(_HOUR)
    assert len(run.owner_rows()) == 1


def test_clone_owner_row_whose_receipt_was_lost_is_not_written_twice() -> None:
    run = _Run()
    run.tick(0)
    append = run.ledger.append

    def _lands_then_raises(*, request_id: str, row: str) -> str:
        append(request_id=request_id, row=row)
        raise LedgerAppendError("the receipt did not arrive")

    run.ledger.append = _lands_then_raises
    run.tick(_HOUR)
    run.ledger.append = append
    run.tick(_HOUR + 3)
    assert len(run.owner_rows()) == 1
