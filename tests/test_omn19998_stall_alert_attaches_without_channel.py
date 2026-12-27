# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lane with no Slack channel still attaches the stall alert consumer (OMN-19998).

The integration runtime on omni-201 was unhealthy every 30 s for four days with
``projection_attachment: 1/9 declared projection(s) have no attached consumer``
naming this node. Its container holds no ``SLACK_CHANNEL_ID``, the contract
declared that secret ``required: true``, and the runtime's required-secret gate
(``gate_manifest_on_required_secrets``) removes any contract whose required
secret is absent before it joins a consumer group. The health monitor reads the
full discovery manifest, so it counted the gated node as a projection with no
consumer.

The handler already owns a missing channel: the decision is recorded as
undelivered on the terminal event and logged, never swallowed. The contract
therefore must not gate attachment on that secret.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import SecretStr

from omnimarket.models.enum_consumer_flow_state import EnumConsumerFlowState
from omnimarket.nodes.node_consumer_flow_stall_alert_effect.handlers import (
    HandlerConsumerFlowStallAlert,
)
from omnimarket.nodes.node_consumer_flow_stall_alert_effect.models import (
    ModelConsumerFlowStallAlertTrigger,
    ModelFlowWindowObservation,
    load_stall_alert_policy,
)

NODE_ROOT = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_consumer_flow_stall_alert_effect"
)
CONTRACT_PATH = NODE_ROOT / "contract.yaml"
HANDLER_MODULE = (
    "omnimarket.nodes.node_consumer_flow_stall_alert_effect.handlers."
    "handler_consumer_flow_stall_alert"
)
_EPOCH = datetime(2026, 12, 1, 1, 0, tzinfo=UTC)
_WINDOW = timedelta(minutes=1)


def _runtime_required_secrets(contract: dict[str, Any]) -> tuple[str, ...]:
    """The runtime's own rule (discovery._extract_required_secrets): ``required is True``."""
    secrets = contract.get("secrets")
    if not isinstance(secrets, dict):
        return ()
    return tuple(
        sorted(
            name
            for name, declaration in secrets.items()
            if isinstance(declaration, dict) and declaration.get("required") is True
        )
    )


class _Reader:
    def __init__(self, history: tuple[ModelFlowWindowObservation, ...]) -> None:
        self._history = history

    def read_history(
        self, *, consumer_group: str, topic: str, limit: int
    ) -> tuple[ModelFlowWindowObservation, ...]:
        return self._history[-limit:]


@pytest.mark.unit
def test_the_channel_secret_does_not_gate_attachment() -> None:
    contract = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    assert "SLACK_CHANNEL_ID" in contract["secrets"]
    assert "SLACK_CHANNEL_ID" not in _runtime_required_secrets(contract)


@pytest.mark.unit
def test_no_channel_records_the_alert_undelivered_by_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        HANDLER_MODULE + ".resolve_api_key_loop_safe", lambda *_a, **_kw: None
    )
    policy = load_stall_alert_policy(CONTRACT_PATH)
    history = tuple(
        ModelFlowWindowObservation(
            window_start=_EPOCH + i * _WINDOW,
            window_end=_EPOCH + (i + 1) * _WINDOW,
            flow_state=EnumConsumerFlowState.STALLED,
            messages_in=397,
            messages_out=0,
            messages_dlq=16,
            handler_errors=0,
        )
        for i in range(policy.confirm_windows)
    )
    published: list[tuple[str, bytes]] = []
    handler = HandlerConsumerFlowStallAlert(
        event_publisher=lambda topic, payload: published.append((topic, payload)),
        window_reader=_Reader(history),
    )
    evaluation = handler.handle(
        ModelConsumerFlowStallAlertTrigger.model_validate(
            {
                "rows_upserted": 1,
                "flow_rows": [
                    {
                        "consumer_group": "group",
                        "topic": "topic",
                        "window_start": (_EPOCH + _WINDOW).isoformat(),
                        "window_end": (_EPOCH + 2 * _WINDOW).isoformat(),
                        "flow_state": "STALLED",
                        "messages_in": 397,
                        "messages_out": 0,
                        "messages_dlq": 16,
                        "handler_errors": 0,
                    }
                ],
                "projected": True,
            }
        )
    )
    assert published == []
    assert evaluation.alerts_undelivered == 1
    error = evaluation.deliveries[0].error
    assert error is not None
    assert "SLACK_CHANNEL_ID" in error


def _stalled_history(
    start: datetime, count: int
) -> tuple[ModelFlowWindowObservation, ...]:
    return tuple(
        ModelFlowWindowObservation(
            window_start=start + i * _WINDOW,
            window_end=start + (i + 1) * _WINDOW,
            flow_state=EnumConsumerFlowState.STALLED,
            messages_in=397,
            messages_out=0,
            messages_dlq=16,
            handler_errors=0,
        )
        for i in range(count)
    )


@pytest.mark.unit
def test_a_failed_publish_logs_once_per_key_and_once_when_it_clears(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """OMN-28167: a lane with no channel wrote one ERROR per key per window."""
    channel: list[SecretStr | None] = [None]
    monkeypatch.setattr(
        HANDLER_MODULE + ".resolve_api_key_loop_safe",
        lambda *_a, **_kw: channel[0],
    )
    policy = load_stall_alert_policy(CONTRACT_PATH)
    reader = _Reader(_stalled_history(_EPOCH, policy.confirm_windows))
    published: list[tuple[str, bytes]] = []
    handler = HandlerConsumerFlowStallAlert(
        event_publisher=lambda topic, payload: published.append((topic, payload)),
        window_reader=reader,
    )
    trigger = ModelConsumerFlowStallAlertTrigger.model_validate(
        {
            "rows_upserted": 1,
            "flow_rows": [
                {
                    "consumer_group": "group",
                    "topic": "topic",
                    "window_start": _EPOCH.isoformat(),
                    "window_end": (_EPOCH + _WINDOW).isoformat(),
                    "flow_state": "STALLED",
                    "messages_in": 397,
                    "messages_out": 0,
                    "messages_dlq": 16,
                    "handler_errors": 0,
                }
            ],
            "projected": True,
        }
    )
    caplog.set_level(logging.INFO, logger=HANDLER_MODULE)

    def lines(mark: str) -> list[str]:
        return [
            r.getMessage()
            for r in caplog.records
            if r.name == HANDLER_MODULE and mark in r.getMessage()
        ]

    for _ in range(3):
        assert handler.handle(trigger).alerts_undelivered == 1
    assert len(lines("NOT published")) == 1

    # The next renotify bucket is a new idempotency key, so it is said once more.
    later = _EPOCH + timedelta(seconds=policy.renotify_after_seconds)
    reader._history = _stalled_history(later, policy.confirm_windows)
    for _ in range(3):
        assert handler.handle(trigger).alerts_undelivered == 1
    assert len(lines("NOT published")) == 2
    assert lines("publishing again") == []

    channel[0] = SecretStr("C-test")
    for _ in range(3):
        assert handler.handle(trigger).alerts_undelivered == 0
    assert len(published) == 3
    assert len(lines("publishing again")) == 1
    assert len(lines("NOT published")) == 2


def _stalled_trigger(topic: str, *groups: str) -> ModelConsumerFlowStallAlertTrigger:
    return ModelConsumerFlowStallAlertTrigger.model_validate(
        {
            "rows_upserted": 1,
            "flow_rows": [
                {
                    "consumer_group": group,
                    "topic": topic,
                    "window_start": _EPOCH.isoformat(),
                    "window_end": (_EPOCH + _WINDOW).isoformat(),
                    "flow_state": "STALLED",
                    "messages_in": 397,
                    "messages_out": 0,
                    "messages_dlq": 16,
                    "handler_errors": 0,
                }
                for group in groups or ("group",)
            ],
            "projected": True,
        }
    )


@pytest.mark.unit
def test_a_failed_publish_logs_once_per_key_and_another_topic_leaves_it_standing(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """OMN-28167: success on a second topic does not clear the first one's failure."""
    channel: list[SecretStr | None] = [None]
    monkeypatch.setattr(
        HANDLER_MODULE + ".resolve_api_key_loop_safe",
        lambda *_a, **_kw: channel[0],
    )
    policy = load_stall_alert_policy(CONTRACT_PATH)
    handler = HandlerConsumerFlowStallAlert(
        event_publisher=lambda _topic, _payload: None,
        window_reader=_Reader(_stalled_history(_EPOCH, policy.confirm_windows)),
    )
    caplog.set_level(logging.INFO, logger=HANDLER_MODULE)

    def recovery_lines() -> list[str]:
        return [
            r.getMessage()
            for r in caplog.records
            if r.name == HANDLER_MODULE and "publishing again" in r.getMessage()
        ]

    assert handler.handle(_stalled_trigger("first")).alerts_undelivered == 1

    channel[0] = SecretStr("C-test")
    assert handler.handle(_stalled_trigger("second")).alerts_undelivered == 0
    assert recovery_lines() == []

    for _ in range(2):
        assert handler.handle(_stalled_trigger("first")).alerts_undelivered == 0
    assert len(recovery_lines()) == 1
    assert "consumer_group=group topic=first " in recovery_lines()[0]


@pytest.mark.unit
def test_a_failed_publish_logs_once_per_key_for_each_consumer_group_of_one_topic(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """OMN-28167: two groups on one topic fail and recover apart; a new failure is said again."""
    channel: list[SecretStr | None] = [None]
    monkeypatch.setattr(
        HANDLER_MODULE + ".resolve_api_key_loop_safe",
        lambda *_a, **_kw: channel[0],
    )
    policy = load_stall_alert_policy(CONTRACT_PATH)
    reader = _Reader(_stalled_history(_EPOCH, policy.confirm_windows))
    bus_errors: list[str] = []

    def publish(_topic: str, _payload: bytes) -> None:
        if bus_errors:
            raise ConnectionError(bus_errors[0])

    handler = HandlerConsumerFlowStallAlert(
        event_publisher=publish, window_reader=reader
    )
    caplog.set_level(logging.INFO, logger=HANDLER_MODULE)

    def said(*groups: str) -> tuple[dict[str, str], list[tuple[int, str]]]:
        """Each group's key, and the lines the handler wrote for this trigger."""
        caplog.clear()
        evaluation = handler.handle(_stalled_trigger("topic", *groups))
        assert [d.consumer_group for d in evaluation.deliveries] == list(groups)
        return (
            {d.consumer_group: d.idempotency_key for d in evaluation.deliveries},
            [
                (r.levelno, r.getMessage())
                for r in caplog.records
                if r.name == HANDLER_MODULE
            ],
        )

    def failed(group: str, key: str, reason: str) -> tuple[int, str]:
        return (
            logging.ERROR,
            f"Stall alert DECIDED but NOT published: consumer_group={group} "
            f"topic=topic outcome=FAIL_CONFIRMED_STALL idempotency_key={key} "
            f"reason={reason} (logged once for this key)",
        )

    def again(group: str, key: str, count: int) -> tuple[int, str]:
        return (
            logging.WARNING,
            f"Stall alert publishing again: consumer_group={group} topic=topic "
            f"idempotency_key={key}; {count} earlier key(s) were not published",
        )

    keys, lines = said("a", "b")
    assert keys["a"] != keys["b"]
    assert [line.split(" reason=")[0] for _, line in lines] == [
        failed(group, keys[group], "")[1].split(" reason=")[0] for group in ("a", "b")
    ]
    assert {level for level, _ in lines} == {logging.ERROR}
    assert all("SLACK_CHANNEL_ID" in line for _, line in lines)
    assert said("a", "b") == (keys, [])

    # The next renotify bucket is a second key for each group.
    later = _EPOCH + timedelta(seconds=policy.renotify_after_seconds)
    reader._history = _stalled_history(later, policy.confirm_windows)
    keys, lines = said("a", "b")
    assert len(lines) == 2

    # One group's publish leaves the other group's failure standing.
    channel[0] = SecretStr("C-test")
    assert said("a") == ({"a": keys["a"]}, [again("a", keys["a"], 2)])
    assert said("a") == ({"a": keys["a"]}, [])
    assert said("b") == ({"b": keys["b"]}, [again("b", keys["b"], 2)])

    # A failure after the recovery is a new one, whatever its cause, and is said once.
    bus_errors.append("bus down")
    reason = "ConnectionError: bus down"
    assert said("a") == ({"a": keys["a"]}, [failed("a", keys["a"], reason)])
    assert said("a") == ({"a": keys["a"]}, [])
    bus_errors.clear()
    assert said("a", "b") == (keys, [again("a", keys["a"], 1)])
