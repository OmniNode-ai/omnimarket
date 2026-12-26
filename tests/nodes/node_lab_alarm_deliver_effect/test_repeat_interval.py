# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An open episode is raised again after the repeat interval the delivery settings declare (OMN-28290).

Golden: an episode still in ALARM at the interval is posted and routed to its owner again, naming how long it
has been open, and again one interval after that. Failing control: one second inside the interval nothing is
posted, and with no interval declared nothing is ever posted again. Episode: an OK ends it, so a later raise is
a fresh one. Error: a refused repeat is retried on the next request. No repeat appends a second FRICTION row.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    EnumDeliveryStep,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmChannel,
    InMemoryAlarmLedger,
    InMemoryDeliveryState,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver import (
    HandlerLabAlarmDeliver,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay

pytestmark = pytest.mark.unit

_NODE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_lab_alarm_deliver_effect"
)
_OWNER = "example_condition"
_UNROUTED = "consumer_group_lag"
_EVIDENCE = "2 groups read; growth of 1 or more"
_START = datetime(2026, 11, 12, 6, 0, tzinfo=UTC)


def _overlay() -> ModelDeliveryOverlay:
    return ModelDeliveryOverlay.model_validate(
        yaml.safe_load((_NODE / "overlay.example.yaml").read_text(encoding="utf-8"))
    )


def _overlay_with_interval(minutes: int) -> ModelDeliveryOverlay:
    return _overlay().model_copy(update={"repeat_interval_minutes": minutes})


class _Clock:
    def __init__(self) -> None:
        self.now = _START

    def __call__(self) -> datetime:
        return self.now


def _build(
    state: InMemoryDeliveryState | None = None,
    overlay: ModelDeliveryOverlay | None = None,
) -> tuple[
    HandlerLabAlarmDeliver,
    InMemoryAlarmChannel,
    InMemoryAlarmLedger,
    InMemoryDeliveryState,
    _Clock,
]:
    channel, ledger, clock = InMemoryAlarmChannel(), InMemoryAlarmLedger(), _Clock()
    held = state or InMemoryDeliveryState()
    handler = HandlerLabAlarmDeliver(
        overlay=overlay or _overlay(),
        channel=channel,
        ledger=ledger,
        state=held,
        clock=clock,
    )
    return handler, channel, ledger, held, clock


def _alarm(subject: str = "group-a", condition: str = _OWNER) -> ModelLabAlarm:
    return ModelLabAlarm(
        condition=condition, subject=subject, detail="lag grew 3->9 | for 3 samples"
    )


def _request(
    condition: str = _OWNER,
    outcome: EnumDeliveryCondition = EnumDeliveryCondition.ALARM,
    alarms: tuple[ModelLabAlarm, ...] | None = None,
) -> ModelLabAlarmDeliveryRequest:
    if alarms is None:
        alarms = (
            (_alarm(condition=condition),)
            if outcome is EnumDeliveryCondition.ALARM
            else ()
        )
    return ModelLabAlarmDeliveryRequest(
        correlation_id="c-1",
        condition=condition,
        outcome=outcome,
        alarms=alarms,
        evidence=_EVIDENCE,
    )


def _pushes(channel: InMemoryAlarmChannel) -> list[str]:
    category = _overlay().owner_routes[_OWNER].push_category
    return [text for cat, text in channel.posts if cat == category]


def _channel_texts(channel: InMemoryAlarmChannel) -> list[str]:
    category = _overlay().channel.category
    return [text for cat, text in channel.posts if cat == category]


def _row_kinds(ledger: InMemoryAlarmLedger) -> list[str]:
    return [row.split(" | ")[1] for _, row in ledger.rows]


def _msg_rows(ledger: InMemoryAlarmLedger) -> list[tuple[str, str]]:
    return [(rid, row) for rid, row in ledger.rows if " | MSG | " in row]


# ---------------------------------------------------------------------------
# Overlay field acceptance
# ---------------------------------------------------------------------------


def test_overlay_accepts_repeat_interval_minutes_via_model_copy() -> None:
    overlay = _overlay_with_interval(60)
    assert overlay.repeat_interval_minutes == 60


def test_overlay_accepts_repeat_interval_minutes_via_yaml_dict() -> None:
    raw = yaml.safe_load((_NODE / "overlay.example.yaml").read_text(encoding="utf-8"))
    raw["repeat_interval_minutes"] = 30
    overlay = ModelDeliveryOverlay.model_validate(raw)
    assert overlay.repeat_interval_minutes == 30


def test_overlay_defaults_repeat_interval_minutes_to_none() -> None:
    overlay = _overlay()
    assert overlay.repeat_interval_minutes is None


# ---------------------------------------------------------------------------
# Suppression before the interval
# ---------------------------------------------------------------------------


def test_no_post_one_second_before_interval() -> None:
    handler, channel, ledger, _, clock = _build(overlay=_overlay_with_interval(60))
    handler.handle(_request())

    clock.now = _START + timedelta(minutes=60) - timedelta(seconds=1)
    result = handler.handle(_request())

    assert result.outcome is EnumDeliveryOutcome.NOTHING_NEW
    [delivery] = result.deliveries
    assert delivery.channel is EnumDeliveryStep.SUPPRESSED
    assert delivery.owner is EnumDeliveryStep.NOT_DUE
    # Only the initial raise posts; no repeat yet.
    assert len(channel.posts) == 2  # one channel post and one push
    assert len(_msg_rows(ledger)) == 1


# ---------------------------------------------------------------------------
# Post at exactly the interval
# ---------------------------------------------------------------------------


def test_post_at_exactly_the_interval() -> None:
    handler, channel, ledger, _, clock = _build(overlay=_overlay_with_interval(60))
    handler.handle(_request())

    clock.now = _START + timedelta(minutes=60)
    result = handler.handle(_request())

    assert result.outcome is EnumDeliveryOutcome.DELIVERED
    [delivery] = result.deliveries
    assert delivery.channel is EnumDeliveryStep.DELIVERED
    assert delivery.owner is EnumDeliveryStep.DELIVERED

    # Two MSG rows: initial + first repeat.
    msg = _msg_rows(ledger)
    assert len(msg) == 2

    # Both texts reference "still open after 1h" and the episode start stamp.
    push_texts = _pushes(channel)
    assert "still open after 1h" in _channel_texts(channel)[-1]
    repeat_push = push_texts[-1]
    assert "still open after 1h" in repeat_push
    assert "2026-11-12T06:00:00Z" in repeat_push

    repeat_msg = msg[-1][1]
    assert "still open after 1h" in repeat_msg
    assert "2026-11-12T06:00:00Z" in repeat_msg


def test_no_second_friction_row_on_repeat() -> None:
    handler, _, ledger, _, clock = _build(overlay=_overlay_with_interval(60))
    handler.handle(_request())

    clock.now = _START + timedelta(minutes=60)
    handler.handle(_request())

    friction_rows = [(rid, row) for rid, row in ledger.rows if " | FRICTION | " in row]
    assert len(friction_rows) == 1


# ---------------------------------------------------------------------------
# Second repeat says "still open after 2h"
# ---------------------------------------------------------------------------


def test_second_repeat_says_still_open_after_2h() -> None:
    handler, channel, ledger, _, clock = _build(overlay=_overlay_with_interval(60))
    handler.handle(_request())

    clock.now = _START + timedelta(minutes=60)
    handler.handle(_request())

    clock.now = _START + timedelta(minutes=120)
    result = handler.handle(_request())

    assert result.outcome is EnumDeliveryOutcome.DELIVERED
    msg = _msg_rows(ledger)
    assert len(msg) == 3

    second_repeat_msg = msg[-1][1]
    assert "still open after 2h" in second_repeat_msg
    assert "2026-11-12T06:00:00Z" in second_repeat_msg

    push_texts = _pushes(channel)
    second_repeat_push = push_texts[-1]
    assert "still open after 2h" in second_repeat_push


# ---------------------------------------------------------------------------
# No interval: a week later is not posted again
# ---------------------------------------------------------------------------


def test_no_interval_means_no_repeat_after_a_week() -> None:
    handler, channel, ledger, _, clock = _build()  # default overlay, no interval

    handler.handle(_request())

    clock.now = _START + timedelta(days=7)
    result = handler.handle(_request())

    assert result.outcome is EnumDeliveryOutcome.NOTHING_NEW
    [delivery] = result.deliveries
    assert delivery.channel is EnumDeliveryStep.SUPPRESSED
    assert delivery.owner is EnumDeliveryStep.NOT_DUE
    assert len(channel.posts) == 2  # one channel post and one push
    assert len(_msg_rows(ledger)) == 1


# ---------------------------------------------------------------------------
# OK ends the episode; re-raise is fresh
# ---------------------------------------------------------------------------


def test_ok_ends_episode_and_reraise_is_fresh_without_still_open() -> None:
    handler, channel, ledger, _, clock = _build(overlay=_overlay_with_interval(60))
    handler.handle(_request())

    # OK clears the episode.
    cleared = handler.handle(_request(outcome=EnumDeliveryCondition.OK))
    assert cleared.cleared == (f"{_OWNER}:group-a",)

    # Re-raise after OK, past the owner route's window, is a fresh raise.
    clock.now = _START + timedelta(days=1)
    result = handler.handle(_request())

    assert result.outcome is EnumDeliveryOutcome.DELIVERED
    [delivery] = result.deliveries
    assert delivery.channel is EnumDeliveryStep.DELIVERED
    assert delivery.owner is EnumDeliveryStep.DELIVERED

    # The fresh raise text must NOT contain "still open".
    push_texts = _pushes(channel)
    fresh_push = push_texts[-1]
    assert "still open" not in fresh_push

    msg = _msg_rows(ledger)
    fresh_msg = msg[-1][1]
    assert "still open" not in fresh_msg
    assert "still open" not in _channel_texts(channel)[-1]


# ---------------------------------------------------------------------------
# Refused repeat post is retried on the next request
# ---------------------------------------------------------------------------


def test_refused_repeat_post_is_retried_on_next_request() -> None:
    handler, channel, ledger, _, clock = _build(overlay=_overlay_with_interval(60))
    handler.handle(_request())

    clock.now = _START + timedelta(minutes=60)
    channel.refuse = "transient network error"
    result = handler.handle(_request())

    assert result.outcome is EnumDeliveryOutcome.FAILED
    [delivery] = result.deliveries
    assert delivery.channel is EnumDeliveryStep.FAILED
    assert len(channel.posts) == 2

    channel.refuse = None
    clock.now = _START + timedelta(minutes=65)
    [retried] = handler.handle(_request()).deliveries

    assert retried.channel is EnumDeliveryStep.DELIVERED
    assert len(_channel_texts(channel)) == 2
    assert len(_pushes(channel)) == 2
    assert "still open after 1h 5m" in _channel_texts(channel)[-1]
    # The MSG row landed with the refused push; the retry sends the same request id.
    assert len(_msg_rows(ledger)) == 2


def test_an_unrouted_condition_is_posted_again_with_no_msg_row() -> None:
    handler, channel, ledger, _, clock = _build(overlay=_overlay_with_interval(45))
    handler.handle(_request(condition=_UNROUTED))

    clock.now = _START + timedelta(minutes=45)
    [delivery] = handler.handle(_request(condition=_UNROUTED)).deliveries

    assert delivery.channel is EnumDeliveryStep.DELIVERED
    assert delivery.owner is EnumDeliveryStep.NOT_DUE
    assert "still open after 45m" in _channel_texts(channel)[-1]
    assert _msg_rows(ledger) == []


def test_an_indeterminate_read_past_the_interval_posts_nothing() -> None:
    handler, channel, _, _, clock = _build(overlay=_overlay_with_interval(60))
    handler.handle(_request())

    clock.now = _START + timedelta(minutes=600)
    handler.handle(_request(outcome=EnumDeliveryCondition.INDETERMINATE))

    assert len(channel.posts) == 2


def test_an_interval_below_one_minute_is_refused() -> None:
    raw = yaml.safe_load((_NODE / "overlay.example.yaml").read_text(encoding="utf-8"))
    raw["repeat_interval_minutes"] = 0
    with pytest.raises(ValidationError):
        ModelDeliveryOverlay.model_validate(raw)


@pytest.mark.parametrize("repeats", [True, False])
def test_a_condition_the_caller_holds_or_drops_has_no_repeat(repeats: bool) -> None:
    channel, clock = InMemoryAlarmChannel(), _Clock()
    handler = HandlerLabAlarmDeliver(
        overlay=_overlay_with_interval(60),
        channel=channel,
        ledger=InMemoryAlarmLedger(),
        state=InMemoryDeliveryState(),
        clock=clock,
        repeats=lambda _condition: repeats,
    )
    handler.handle(_request())

    clock.now = _START + timedelta(minutes=60)
    handler.handle(_request())

    assert len(_channel_texts(channel)) == (2 if repeats else 1)
