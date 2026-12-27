# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab-wide placement outage through the delivery, replaying the two recorded outages (OMN-27317).

Host names are synthetic; the times, the error classes and the shape of each outage are the ticket's:
a clone refusal on most hosts with a plugin refusal on one (22:19Z to 23:20Z), then a loader KeyError
on every host (from 00:52Z).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarmDeliveryRequest,
    ModelPlacementAttempt,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmChannel,
    InMemoryAlarmLedger,
    InMemoryDeliveryState,
    InMemoryFiveWhysStarter,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.runtime_adapters import (
    CommandFiveWhysStarter,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver import (
    HandlerLabAlarmDeliver,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay
from omnimarket.nodes.node_lab_alarm_deliver_effect.placement_outage import (
    PlacementOutageEpisodes,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.protocols import (
    FiveWhysStartError,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.runtime_lab_alarm_deliver import (
    build_handler,
)

pytestmark = pytest.mark.unit

CONDITION = "lab_wide_placement_outage"
EXAMPLE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_lab_alarm_deliver_effect/overlay.example.yaml"
)
FIRST_START = datetime(2026, 12, 10, 22, 19, tzinfo=UTC)
FIRST_END = datetime(2026, 12, 10, 23, 20, tzinfo=UTC)
SECOND_START = datetime(2026, 12, 11, 0, 52, tzinfo=UTC)
SECOND_END = datetime(2026, 12, 11, 1, 25, tzinfo=UTC)


def _refusals(
    start: datetime, end: datetime, classes: dict[str, str]
) -> list[ModelPlacementAttempt]:
    """Each host refuses once every four minutes, the hosts one minute apart."""
    out: list[ModelPlacementAttempt] = []
    for offset, (host, error_class) in enumerate(classes.items()):
        at = start + timedelta(minutes=offset)
        while at <= end:
            out.append(
                ModelPlacementAttempt(
                    at=at, host=host, placed=False, error_class=error_class
                )
            )
            at += timedelta(minutes=4)
    return out


FIRST_OUTAGE = _refusals(
    FIRST_START,
    FIRST_END,
    {
        "host-a": "clone-missing",
        "host-b": "plugin-stale",
        "host-c": "clone-missing",
        "host-d": "clone-missing",
    },
)
SECOND_OUTAGE = _refusals(
    SECOND_START,
    SECOND_END,
    dict.fromkeys(("host-a", "host-b", "host-c", "host-d"), "KeyError target"),
)


class Rig:
    def __init__(self, **outage: object) -> None:
        raw = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
        raw["placement_outage"].update(outage)
        self.now = FIRST_START
        self.channel = InMemoryAlarmChannel()
        self.ledger = InMemoryAlarmLedger()
        self.starter = InMemoryFiveWhysStarter()
        overlay = ModelDeliveryOverlay.model_validate(raw)
        assert overlay.placement_outage is not None
        self.handler = HandlerLabAlarmDeliver(
            overlay=overlay,
            channel=self.channel,
            ledger=self.ledger,
            state=InMemoryDeliveryState(),
            clock=lambda: self.now,
            placement_outage=PlacementOutageEpisodes(
                settings=overlay.placement_outage,
                request_namespace=overlay.ledger.request_namespace,
                five_whys=self.starter,
                state=InMemoryDeliveryState(),
            ),
        )

    def tick(self, at: datetime, attempts: list[ModelPlacementAttempt]):
        self.now = at
        return self.handler.handle(
            ModelLabAlarmDeliveryRequest(
                correlation_id=f"tick-{at.isoformat()}",
                condition=CONDITION,
                outcome=EnumDeliveryCondition.INDETERMINATE,
                placement_attempts=tuple(a for a in attempts if a.at <= at),
            )
        )

    def replay(
        self,
        start: datetime,
        end: datetime,
        attempts: list[ModelPlacementAttempt],
    ) -> datetime | None:
        """Tick every minute; return the first tick that posted."""
        raised = None
        at = start
        while at <= end:
            before = len(self.channel.posts)
            self.tick(at, attempts)
            if raised is None and len(self.channel.posts) > before:
                raised = at
            at += timedelta(minutes=1)
        return raised


def test_ac1_first_outage_raises_one_row_for_the_whole_pool() -> None:
    rig = Rig()
    assert rig.replay(FIRST_START, FIRST_END, FIRST_OUTAGE) is not None
    assert len(rig.ledger.rows) == 1
    row = rig.ledger.rows[0][1]
    assert f"condition={CONDITION}" in row
    assert "error class clone-missing" in row
    assert "host-a" in row
    assert "host-c" in row
    assert "first 2026-12-10T22:19:00Z" in row
    assert "last 2026-12-10T" in row


def test_ac2_second_outage_raises_within_fifteen_minutes() -> None:
    rig = Rig()
    raised = rig.replay(SECOND_START, SECOND_END, SECOND_OUTAGE)
    assert raised is not None
    assert raised <= SECOND_START + timedelta(minutes=15)
    assert "KeyError target" in rig.ledger.rows[0][1]
    # Raised at the third refusal, so the row names the hosts that had refused by then.
    assert "on hosts host-a, host-b, host-c;" in rig.ledger.rows[0][1]


@pytest.mark.parametrize(
    ("start", "end", "attempts"),
    [
        (FIRST_START, FIRST_END, FIRST_OUTAGE),
        (SECOND_START, SECOND_END, SECOND_OUTAGE),
    ],
    ids=["first", "second"],
)
def test_ac3_one_push_and_one_five_whys_per_outage(
    start: datetime, end: datetime, attempts: list[ModelPlacementAttempt]
) -> None:
    rig = Rig()
    rig.replay(start, end, attempts)
    assert len(rig.channel.posts) == 1
    assert len(rig.starter.started) == 1
    lane, ticket, brief = rig.starter.started[0]
    assert lane.startswith("example-five-whys-")
    assert ticket == "OMN-3"
    assert "lab-pool-" in brief


def test_ac3_a_later_outage_pushes_again() -> None:
    rig = Rig()
    success = ModelPlacementAttempt(
        at=FIRST_END + timedelta(minutes=1), host="host-a", placed=True
    )
    both = [*FIRST_OUTAGE, success, *SECOND_OUTAGE]
    rig.replay(FIRST_START, FIRST_END + timedelta(minutes=2), both)
    rig.replay(SECOND_START, SECOND_END, both)
    assert len(rig.channel.posts) == 2
    assert len(rig.ledger.rows) == 2
    assert len({lane for lane, _, _ in rig.starter.started}) == 2


def test_ac3_a_failed_five_whys_start_is_retried_and_started_once() -> None:
    rig = Rig()
    rig.starter.refuse = "no host"
    result = rig.tick(SECOND_START + timedelta(minutes=10), SECOND_OUTAGE)
    assert result.outcome is EnumDeliveryOutcome.FAILED
    assert "five-whys: no host" in result.failure
    rig.starter.refuse = None
    rig.tick(SECOND_START + timedelta(minutes=11), SECOND_OUTAGE)
    rig.tick(SECOND_START + timedelta(minutes=12), SECOND_OUTAGE)
    assert len(rig.starter.started) == 1
    assert len(rig.channel.posts) == 1


def test_ac4_a_success_inside_the_window_raises_nothing() -> None:
    rig = Rig()
    success = ModelPlacementAttempt(
        at=SECOND_START + timedelta(minutes=1), host="host-b", placed=True
    )
    rig.replay(
        SECOND_START,
        SECOND_START + timedelta(minutes=15),
        [*SECOND_OUTAGE, success],
    )
    assert rig.channel.posts == []
    assert rig.starter.started == []


def test_ac4_a_success_clears_the_open_alarm() -> None:
    rig = Rig()
    rig.tick(SECOND_START + timedelta(minutes=10), SECOND_OUTAGE)
    success = ModelPlacementAttempt(
        at=SECOND_START + timedelta(minutes=11), host="host-b", placed=True
    )
    result = rig.tick(SECOND_START + timedelta(minutes=12), [*SECOND_OUTAGE, success])
    assert len(result.cleared) == 1
    assert result.cleared[0].startswith(f"{CONDITION}:")


@pytest.mark.parametrize(
    "bounds",
    [
        {"placement_outage_min_refusals": 1000},
        {"placement_outage_window_seconds": 60, "placement_outage_min_refusals": 3},
    ],
)
def test_ac4_threshold_and_window_are_overlay_keys(bounds: dict[str, object]) -> None:
    rig = Rig(**bounds)
    assert rig.replay(SECOND_START, SECOND_END, SECOND_OUTAGE) is None


def test_ac3_an_owner_route_that_would_push_twice_is_refused() -> None:
    raw = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    raw["owner_routes"][CONDITION] = dict(raw["owner_routes"]["example_condition"])
    with pytest.raises(ValueError, match="second push"):
        ModelDeliveryOverlay.model_validate(raw)


def test_a_delivery_with_no_outage_block_fails_loud() -> None:
    raw = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    del raw["placement_outage"]
    channel = InMemoryAlarmChannel()
    handler = HandlerLabAlarmDeliver(
        overlay=ModelDeliveryOverlay.model_validate(raw),
        channel=channel,
        ledger=InMemoryAlarmLedger(),
        state=InMemoryDeliveryState(),
        clock=lambda: SECOND_END,
    )
    result = handler.handle(
        ModelLabAlarmDeliveryRequest(
            correlation_id="unwired",
            condition=CONDITION,
            outcome=EnumDeliveryCondition.INDETERMINATE,
            placement_attempts=tuple(SECOND_OUTAGE),
        )
    )
    assert result.outcome is EnumDeliveryOutcome.FAILED
    assert channel.posts == []


def test_the_built_delivery_reads_an_outage_from_the_overlay() -> None:
    raw = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    handler = build_handler(
        ModelDeliveryOverlay.model_validate(raw),
        clock=lambda: SECOND_START + timedelta(minutes=10),
    )
    result = handler.handle(
        ModelLabAlarmDeliveryRequest(
            correlation_id="built",
            condition=CONDITION,
            outcome=EnumDeliveryCondition.INDETERMINATE,
            placement_attempts=tuple(SECOND_OUTAGE),
        )
    )
    assert result.outcome is EnumDeliveryOutcome.DELIVERED
    assert [d.five_whys.value for d in result.deliveries] == ["delivered"]


def test_the_runtime_starter_writes_the_brief_and_reports_a_failed_command(
    tmp_path: Path,
) -> None:
    CommandFiveWhysStarter(("true", "{lane}", "{brief_path}"), tmp_path, 30).start(
        lane="why-1", ticket="OMN-3", brief="the brief"
    )
    assert (tmp_path / "why-1.brief.md").read_text(encoding="utf-8") == "the brief"
    with pytest.raises(FiveWhysStartError, match="exit 1"):
        CommandFiveWhysStarter(("false",), tmp_path, 30).start(
            lane="why-2", ticket="OMN-3", brief="the brief"
        )
