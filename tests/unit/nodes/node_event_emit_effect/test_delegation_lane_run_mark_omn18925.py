# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A delegation run a lane starts from code is declared synthetic (OMN-18925 AC44).

The lane runner names the lane in ``ONEX_LANE``. ``onex delegate`` names that lane
on every run it starts, so a terminal from a lane process that names no caller lane
is a run code started directly, such as a probe. The handler is driven as the
in-process delegate path drives it.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest

from omnimarket.events.emit_effect_topic_publisher import EmitEffectTopicPublisher
from omnimarket.models.delegation.delegation_caller_lane import (
    DELEGATION_CALLER_LANE_METADATA_KEY,
)
from omnimarket.nodes.contract_topics import codex_topic, contract_section
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from omnimarket.nodes.node_event_emit_effect.handlers.handler_event_emit_effect import (
    HandlerEventEmitEffect,
)
from omnimarket.nodes.node_event_emit_effect.models.model_emit_request import (
    JsonType,
    ModelEmitRequest,
)
from omnimarket.nodes.node_event_emit_effect.spool.spool_outbox import SpoolOutbox
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_llm_delegation_call_result import (
    ModelLlmDelegationCallResult,
)

pytestmark = pytest.mark.unit

_TERMINALS = ("delegate_skill_completed", "delegate_skill_failed")
_LANE = "probe-lane-omn18925"
_NODE_CONTRACT = (
    Path(__file__).resolve().parents[4]
    / "src/omnimarket/nodes/node_event_emit_effect/contract.yaml"
)


class _Capture:
    """Records what reaches the bus; ``fail`` leaves the event in the spool."""

    def __init__(self, *, fail: bool = False) -> None:
        self.payloads: list[JsonType] = []
        self._fail = fail

    def publish(
        self,
        topic: str,
        payload: JsonType,
        *,
        key: str | None,
        correlation_id: str | None,
        content_event_id: str | None,
        timeout_seconds: float | None = None,
    ) -> None:
        if self._fail:
            raise RuntimeError("broker away")
        self.payloads.append(payload)


def _in_a_lane(monkeypatch: pytest.MonkeyPatch, lane: str | None = _LANE) -> None:
    """A process that is no test run, with the lane name the runner sets.

    Called from the test body: pytest sets its own variable again after setup.
    """
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("ONEX_TEST_CONTEXT", raising=False)
    if lane is None:
        monkeypatch.delenv("ONEX_LANE", raising=False)
    else:
        monkeypatch.setenv("ONEX_LANE", lane)


def _send(
    tmp_path: Path,
    payload: dict[str, JsonType],
    *,
    terminal: str = "delegate_skill_failed",
    fail: bool = False,
) -> tuple[_Capture, SpoolOutbox]:
    capture = _Capture(fail=fail)
    spool = SpoolOutbox(tmp_path / "spool")
    HandlerEventEmitEffect(spool=spool, publish_adapter=capture).handle(
        ModelEmitRequest(
            event_type="delegate_skill.failed",
            topic=codex_topic(terminal),
            payload=payload,
            event_id="delegate-skill-terminal-omn18925-lane",
        )
    )
    return capture, spool


def _sent(capture: _Capture) -> dict[str, JsonType]:
    (payload,) = capture.payloads
    assert isinstance(payload, dict)
    return payload


@pytest.mark.parametrize("terminal", _TERMINALS)
def test_a_lane_run_that_names_no_caller_lane_is_published_synthetic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, terminal: str
) -> None:
    _in_a_lane(monkeypatch)

    capture, _ = _send(tmp_path, {"status": "failed"}, terminal=terminal)

    assert _sent(capture)["provenance"] == {
        "source": "lane_run",
        "traffic_class": "synthetic",
        "source_surface": _LANE,
    }


def test_the_spooled_event_already_carries_the_lane_mark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A later drain, by a process that is in no lane, sends the bytes spooled here."""
    _in_a_lane(monkeypatch)

    _, spool = _send(tmp_path, {"status": "failed"}, fail=True)

    (spooled,) = list(spool.spool_dir.glob("*.json"))
    record = json.loads(spooled.read_text(encoding="utf-8"))
    assert record["payload"]["provenance"]["source_surface"] == _LANE


def test_a_run_that_names_its_caller_lane_is_sent_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``onex delegate`` names the lane, so a lane's real drafting stays counted."""
    _in_a_lane(monkeypatch)
    payload: dict[str, JsonType] = {
        "status": "failed",
        DELEGATION_CALLER_LANE_METADATA_KEY: _LANE,
    }

    capture, _ = _send(tmp_path, payload)

    assert "provenance" not in _sent(capture)


@pytest.mark.parametrize("traffic_class", ["organic", "shadow", "synthetic"])
def test_a_class_a_lane_run_declares_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, traffic_class: str
) -> None:
    _in_a_lane(monkeypatch)
    declared: dict[str, JsonType] = {
        "source": "codex",
        "traffic_class": traffic_class,
        "source_surface": "some_surface",
    }

    capture, _ = _send(tmp_path, {"status": "failed", "provenance": declared})

    assert _sent(capture)["provenance"] == declared


def test_a_process_in_no_lane_marks_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _in_a_lane(monkeypatch, lane=None)

    capture, _ = _send(tmp_path, {"status": "failed"})

    assert "provenance" not in _sent(capture)


def test_a_run_code_starts_on_the_in_process_port_is_published_synthetic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A probe's path: the port's own terminal, no request and so no caller lane.

    The port is the real one. The model answer and the broker are stand-ins, and
    the publisher hands each event to the emit effect as the real one does.
    """
    capture = _Capture()
    spool = SpoolOutbox(tmp_path / "spool")

    class _Publisher:
        def publish(
            self,
            *,
            topic: str,
            event_type: str,
            payload: dict[str, JsonType],
            event_id: str,
            correlation_id: str | None = None,
            partition_key: str | None = None,
        ) -> bool:
            HandlerEventEmitEffect(spool=spool, publish_adapter=capture).handle(
                ModelEmitRequest(
                    event_type=event_type,
                    topic=topic,
                    payload=dict(payload),
                    correlation_id=correlation_id,
                    partition_key=partition_key,
                    event_id=event_id,
                )
            )
            return True

    port = LocalDelegationDispatchPort(
        evidence_db_path=tmp_path / "delegation.sqlite",
        terminal_publisher=cast(EmitEffectTopicPublisher, _Publisher()),
    )
    _in_a_lane(monkeypatch)

    port._project_evidence(
        correlation_id=uuid4(),
        task_type="document",
        endpoint_ref="local",
        model_id="model-stand-in",
        result=ModelLlmDelegationCallResult(
            request_id="req-omn18925-lane",
            success=True,
            content="an answer",
            tokens_in=1,
            tokens_out=2,
            latency_ms=3,
            actual_cost_usd=Decimal("0"),
            savings_usd=Decimal("0"),
        ),
        prompt="summarize the diff",
        source_session_id=None,
        tenant_id="omninode",
        quality_passed=True,
        failure_message="",
        cost_usd=Decimal("0"),
        baseline_savings=None,
        escalation_count=0,
        attempts=[],
        actual_score=None,
        required_bar=None,
    )

    (terminal,) = [
        payload
        for payload in capture.payloads
        if isinstance(payload, dict) and "attempts" in payload
    ]
    provenance = terminal["provenance"]
    assert isinstance(provenance, dict)
    assert provenance["traffic_class"] == "synthetic"
    assert provenance["source_surface"] == _LANE


def test_the_contract_declares_what_the_lane_mark_reads() -> None:
    declared = contract_section(_NODE_CONTRACT, "lane_run_provenance")

    assert declared == {
        "lane_signal": "ONEX_LANE",
        "caller_lane_key": DELEGATION_CALLER_LANE_METADATA_KEY,
        "source": "lane_run",
        "traffic_class": "synthetic",
    }
