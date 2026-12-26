# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A failed or stale lab dev roll alarm names an owner and raises again while it stays open (OMN-28302).

The owner is node_alarm_owner_responder_compute's lane for the alarm's cause, stamped at the episode's first
raise. Stale: the dev-image-stale condition through the real delivery handler. Failed: the scheduled rollout's
failed-roll alarm. Both write one MSG row to that owner; past the repeat interval both say how long the episode
has been open, and inside it, or with no interval declared, neither says anything.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.handlers.alarm_owner_ask import AlarmOwners
from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryStep,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.models.lab_rollout.model_lab_rollout_decision import ModelWorkloadImage
from omnimarket.nodes.node_alarm_owner_responder_compute.handlers.handler_alarm_owner_responder import (
    HandlerAlarmOwnerResponder,
)
from omnimarket.nodes.node_lab_alarm.adapters.inmemory_adapters import (
    InMemoryDevImageSource,
    InMemoryGrowthStreaks,
)
from omnimarket.nodes.node_lab_alarm.adapters.routed_delivery_adapters import (
    build_routed_delivery,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_onex_dev_image_stale import (
    CONDITION,
    HandlerOnexDevImageStale,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_onex_dev_image_stale import (
    ModelDevImageReadings,
    ModelOnexDevImageStaleCommand,
    ModelRunningWorkload,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    ModelConditionPersistence,
    ModelOnexDevImageStaleSettings,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmChannel,
    InMemoryAlarmLedger,
    InMemoryDeliveryState,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.owner_adapters import (
    delivery_alarm_owners,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver import (
    HandlerLabAlarmDeliver,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    FileFailedRollAlarm,
    LabRolloutCommandError,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_failed_roll_alarm import (
    HandlerFailedRollAlarm,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_lab_rollout_scheduled import (
    HandlerLabRolloutScheduled,
)
from omnimarket.nodes.node_stall_responder_compute.handlers.handler_stall_cause_responder import (
    lane_name,
)
from tests.nodes.node_lab_rollout_scheduled_effect.test_golden_chain_lab_rollout_scheduled import (
    SETTINGS,
    T0,
    Rig,
    make_ports,
    tick,
)

pytestmark = pytest.mark.unit

_NODES = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes"
_START = datetime(2026, 12, 15, 22, 0, tzinfo=UTC)
_STAMP = "%Y-%m-%dT%H:%M:%SZ"
_INTERVAL = 60


class _Clock:
    def __init__(self) -> None:
        self.now = _START

    def __call__(self) -> datetime:
        return self.now


def _stale(
    interval: int | None,
) -> tuple[Callable[[], object], InMemoryAlarmChannel, InMemoryAlarmLedger, _Clock]:
    """The dev-image-stale condition over the delivery, with no owner route written for it."""
    example = yaml.safe_load(
        (_NODES / "node_lab_alarm_deliver_effect/overlay.example.yaml").read_text(
            encoding="utf-8"
        )
    )
    overlay = ModelDeliveryOverlay.model_validate(example).model_copy(
        update={"repeat_interval_minutes": interval}
    )
    channel, ledger, clock = InMemoryAlarmChannel(), InMemoryAlarmLedger(), _Clock()
    delivery = HandlerLabAlarmDeliver(
        overlay=overlay,
        channel=channel,
        ledger=ledger,
        state=InMemoryDeliveryState(),
        clock=clock,
        owners=delivery_alarm_owners(),
    )
    source = InMemoryDevImageSource(
        ModelDevImageReadings(
            workloads=(
                ModelRunningWorkload(
                    name="runtime",
                    tag="20261214T1906Z-4086189d",
                    image_id="sha256:a",
                    replicas=1,
                ),
            ),
            registry_tags=("20261214T1906Z-4086189d", "20261215T1000Z-bbbbbbbb"),
            newest_merge_at=datetime(2026, 12, 15, 9, 0, tzinfo=UTC),
        )
    )
    handler = HandlerOnexDevImageStale(
        settings=ModelOnexDevImageStaleSettings(
            host_command=("ssh", "example-host"),
            namespace="example-ns",
            workload_selector="app=example",
            registry_tags_url="http://registry.example/v2/runtime/tags/list",
            clone_path="/srv/example",
            branch="origin/dev",
            timeout_seconds=10,
            tag_lag_bound_seconds=3600,
            merge_lag_bound_seconds=3600,
            persistence=ModelConditionPersistence(
                persist_runs=1, streak_path=".onex_state/x.json"
            ),
        ),
        source=source,
        streaks=InMemoryGrowthStreaks(),
        delivery=delivery,
        clock=clock,
    )

    def run() -> object:
        return handler.handle(ModelOnexDevImageStaleCommand(correlation_id="c-1"))

    return run, channel, ledger, clock


def _msg_rows(rows: list[str]) -> list[str]:
    return [row for row in rows if " | MSG | " in row]


def _stale_rows(ledger: InMemoryAlarmLedger) -> list[str]:
    return _msg_rows([row for _, row in ledger.rows])


# The delivery's subject for this breach is the alarm line's own, "dev-image-stale:newer-tag".
_STALE_OWNER = lane_name(
    f"{CONDITION.replace('_', '-')}:dev-image-stale:newer-tag",
    _START.strftime(_STAMP),
)


def test_dev_roll_alarm_names_owner_for_a_stale_image() -> None:
    run, channel, ledger, clock = _stale(None)
    run()
    clock.now += timedelta(minutes=5)
    run()
    rows = _stale_rows(ledger)
    assert len(rows) == 1
    assert f"| to={_STALE_OWNER} |" in rows[0]
    assert any(f"owner {_STALE_OWNER}" in text for _, text in channel.posts)


def test_dev_roll_alarm_raises_again_for_a_stale_image() -> None:
    run, channel, ledger, clock = _stale(_INTERVAL)
    run()
    clock.now = _START + timedelta(minutes=_INTERVAL - 1)
    run()
    assert len(_stale_rows(ledger)) == 1
    clock.now = _START + timedelta(minutes=_INTERVAL)
    run()
    rows = _stale_rows(ledger)
    assert len(rows) == 2
    assert f"| to={_STALE_OWNER} |" in rows[1]
    assert "still open after 1h" in rows[1]
    assert "still open after 1h" in channel.posts[-1][1]


class _Roll:
    """The scheduled rollout with the failed-roll alarm; every apply is refused until ``good``."""

    def __init__(
        self, state_dir: Path, interval: int | None, row_answer: bool = True
    ) -> None:
        self.state_dir = state_dir
        self.interval = interval
        self.sent: list[str] = []
        self.rows: list[str] = []
        self.row_answer = row_answer

    def _send(self, text: str) -> str:
        self.sent.append(text)
        return ""

    def _append(self, row: str, request_id: uuid.UUID) -> tuple[bool, str]:
        if not self.row_answer:
            return False, "the bus did not answer"
        self.rows.append(row)
        return True, ""

    def run(self, at: datetime, *, good: bool = False) -> str:
        rig: Rig = make_ports(
            tags=("20261219T121025Z-f98a6b54", "20261214T1906Z-0f0f0f0f"),
            images=(
                ModelWorkloadImage(image="runtime", tag="20261214T1906Z-0f0f0f0f"),
            ),
            apply_raises=None
            if good
            else LabRolloutCommandError("kubectl exited 1: error: the Job is invalid"),
        )
        alarm = HandlerFailedRollAlarm(
            state=FileFailedRollAlarm(self.state_dir / "failed-roll-alarm.json"),
            send=self._send,
            status=rig.status,
            gate_state_file=self.state_dir / "alarm-post-gate.json",
            owner_row=self._append,
            owners=AlarmOwners(
                responder=HandlerAlarmOwnerResponder(),
                conditions=frozenset({"lab_roll_failed"}),
                owner_required_after_hours=1,
                redispatch_after_hours=24,
            ),
            repeat_interval_minutes=self.interval,
        )
        event = HandlerLabRolloutScheduled(
            ports=replace(rig.ports, alarm=alarm),
            settings=SETTINGS,
            clock=lambda: at,
        ).handle(tick(at))
        assert event is not None
        return event.detail


_ROLL_OWNER = lane_name(f"lab-roll-failed:{SETTINGS.namespace}", T0.strftime(_STAMP))


def test_dev_roll_alarm_names_owner_for_a_failed_roll(tmp_path: Path) -> None:
    roll = _Roll(tmp_path, None)
    roll.run(T0)
    roll.run(T0 + timedelta(hours=5))
    assert len(roll.rows) == 1
    assert " | MSG | " in roll.rows[0]
    assert f"| to={_ROLL_OWNER} |" in roll.rows[0]
    assert len(roll.sent) == 1
    assert f"owner {_ROLL_OWNER}" in roll.sent[0]


def test_dev_roll_alarm_names_owner_after_a_refused_row_is_retried(
    tmp_path: Path,
) -> None:
    roll = _Roll(tmp_path, None, row_answer=False)
    assert "the bus did not answer" in roll.run(T0)
    roll.row_answer = True
    roll.run(T0 + timedelta(minutes=10))
    roll.run(T0 + timedelta(minutes=20))
    assert len(roll.rows) == 1
    assert f"| to={_ROLL_OWNER} |" in roll.rows[0]


def test_dev_roll_alarm_raises_again_for_a_failed_roll(tmp_path: Path) -> None:
    roll = _Roll(tmp_path, _INTERVAL)
    roll.run(T0)
    roll.run(T0 + timedelta(minutes=_INTERVAL - 1))
    assert (len(roll.sent), len(roll.rows)) == (1, 1)
    roll.run(T0 + timedelta(minutes=_INTERVAL))
    assert (len(roll.sent), len(roll.rows)) == (2, 2)
    assert "still open after 1h" in roll.sent[1]
    assert "still open after 1h" in roll.rows[1]
    assert f"| to={_ROLL_OWNER} |" in roll.rows[1]
    roll.run(T0 + timedelta(minutes=_INTERVAL + 10), good=True)
    ended = (len(roll.sent), len(roll.rows))
    roll.run(T0 + timedelta(minutes=3 * _INTERVAL), good=True)
    assert (len(roll.sent), len(roll.rows)) == ended


def test_dev_roll_alarm_names_owner_through_the_routed_delivery_builder() -> None:
    """The builder the lab alarm's conditions run through binds the responder."""
    example = yaml.safe_load(
        (_NODES / "node_lab_alarm_deliver_effect/overlay.example.yaml").read_text(
            encoding="utf-8"
        )
    )
    router = build_routed_delivery(
        ModelDeliveryOverlay.model_validate(example), clock=lambda: _START
    )
    result = router.handle(
        ModelLabAlarmDeliveryRequest(
            correlation_id="c-2",
            condition="onex_dev_image_stale",
            outcome=EnumDeliveryCondition.ALARM,
            alarms=(
                ModelLabAlarm(
                    condition="onex_dev_image_stale",
                    subject="dev-image-stale:newer-tag",
                    detail="a newer tag waits",
                ),
            ),
            evidence="tags read",
        )
    )
    assert [d.owner for d in result.deliveries] == [EnumDeliveryStep.DELIVERED]
