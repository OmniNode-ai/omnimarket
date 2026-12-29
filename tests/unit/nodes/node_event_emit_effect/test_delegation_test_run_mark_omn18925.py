# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A delegation terminal a test run sends is declared synthetic (OMN-18925 AC39).

The marks a test runner leaves are environment names that pytest sets for every
test with or without the repository's conftest, and that a subprocess inherits.
The handler is driven directly, as the in-process delegate path drives it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.nodes.contract_topics import codex_topic, contract_section
from omnimarket.nodes.node_event_emit_effect.handlers.handler_event_emit_effect import (
    HandlerEventEmitEffect,
)
from omnimarket.nodes.node_event_emit_effect.models.model_emit_request import (
    JsonType,
    ModelEmitRequest,
)
from omnimarket.nodes.node_event_emit_effect.spool.spool_outbox import SpoolOutbox

pytestmark = pytest.mark.unit

_TERMINALS = ("delegate_skill_completed", "delegate_skill_failed")
_SIGNALS = ("PYTEST_CURRENT_TEST", "ONEX_TEST_CONTEXT")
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


def _send(
    tmp_path: Path, payload: dict[str, JsonType], *, topic: str, fail: bool = False
) -> tuple[_Capture, SpoolOutbox]:
    capture = _Capture(fail=fail)
    spool = SpoolOutbox(tmp_path / "spool")
    HandlerEventEmitEffect(spool=spool, publish_adapter=capture).handle(
        ModelEmitRequest(
            event_type="delegate_skill.failed",
            topic=topic,
            payload=payload,
            event_id="delegate-skill-terminal-omn18925",
        )
    )
    return capture, spool


def _provenance(capture: _Capture) -> object:
    (payload,) = capture.payloads
    assert isinstance(payload, dict)
    return payload.get("provenance")


@pytest.mark.parametrize("terminal", _TERMINALS)
def test_a_terminal_with_no_provenance_is_published_synthetic(
    tmp_path: Path, terminal: str
) -> None:
    capture, _ = _send(tmp_path, {"status": "failed"}, topic=codex_topic(terminal))

    assert _provenance(capture) == {
        "source": "test_run",
        "traffic_class": "synthetic",
        "source_surface": "test_run",
    }


@pytest.mark.parametrize(
    "event_type", ["delegate_skill.completed", "delegate_skill.failed"]
)
def test_a_terminal_sent_by_event_type_alone_is_published_synthetic(
    tmp_path: Path, event_type: str
) -> None:
    capture = _Capture()

    HandlerEventEmitEffect(
        spool=SpoolOutbox(tmp_path / "spool"), publish_adapter=capture
    ).handle(ModelEmitRequest(event_type=event_type, payload={"status": "failed"}))

    assert _provenance(capture) == {
        "source": "test_run",
        "traffic_class": "synthetic",
        "source_surface": "test_run",
    }


@pytest.mark.parametrize("terminal", _TERMINALS)
def test_a_terminal_is_published_synthetic_with_every_field_it_was_sent_with(
    tmp_path: Path, terminal: str
) -> None:
    sent: dict[str, JsonType] = {
        "status": "failed",
        "correlation_id": "corr-omn18925",
        "error_message": "no model answered",
        "usage": {"prompt_tokens": 3, "completion_tokens": 0},
    }

    capture, _ = _send(tmp_path, dict(sent), topic=codex_topic(terminal))

    (published,) = capture.payloads
    assert isinstance(published, dict)
    assert {name: published.get(name) for name in sent} == sent
    assert published["provenance"] is not None


def test_the_spooled_event_already_carries_the_mark(tmp_path: Path) -> None:
    """A later drain, by a process that is no test, sends the bytes spooled here."""
    _, spool = _send(
        tmp_path,
        {"status": "failed"},
        topic=codex_topic("delegate_skill_failed"),
        fail=True,
    )

    (spooled,) = list(spool.spool_dir.glob("*.json"))
    record = json.loads(spooled.read_text(encoding="utf-8"))
    assert record["payload"]["provenance"]["traffic_class"] == "synthetic"
    assert record["payload"]["status"] == "failed"


def test_the_named_test_context_marks_without_pytest_signal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv("ONEX_TEST_CONTEXT", "unittest")

    capture, _ = _send(
        tmp_path, {"status": "failed"}, topic=codex_topic("delegate_skill_failed")
    )

    assert _provenance(capture) is not None


def test_an_unclassified_provenance_keeps_its_names(tmp_path: Path) -> None:
    declared: dict[str, JsonType] = {
        "source": "codex",
        "traffic_class": "unclassified",
        "source_surface": "some_surface",
        "requested_by": "someone",
    }

    capture, _ = _send(
        tmp_path,
        {"status": "failed", "provenance": declared},
        topic=codex_topic("delegate_skill_failed"),
    )

    assert _provenance(capture) == {**declared, "traffic_class": "synthetic"}


@pytest.mark.parametrize("traffic_class", ["organic", "shadow", "synthetic"])
def test_a_declared_class_is_kept(tmp_path: Path, traffic_class: str) -> None:
    declared: dict[str, JsonType] = {
        "source": "codex",
        "traffic_class": traffic_class,
        "source_surface": "some_surface",
    }

    capture, _ = _send(
        tmp_path,
        {"status": "failed", "provenance": declared},
        topic=codex_topic("delegate_skill_failed"),
    )

    assert _provenance(capture) == declared


def test_a_process_with_no_test_signal_marks_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # ONEX_LANE: a lane process has its own mark, tested beside this file.
    for name in (*_SIGNALS, "ONEX_LANE"):
        monkeypatch.delenv(name, raising=False)

    capture, _ = _send(
        tmp_path, {"status": "failed"}, topic=codex_topic("delegate_skill_failed")
    )

    assert _provenance(capture) is None


def test_another_topic_is_left_as_sent(tmp_path: Path) -> None:
    capture = _Capture()
    HandlerEventEmitEffect(
        spool=SpoolOutbox(tmp_path / "spool"), publish_adapter=capture
    ).handle(
        ModelEmitRequest(event_type="session.started", payload={"session_id": "abc"})
    )

    assert _provenance(capture) is None


def test_the_contract_declares_what_the_handler_marks() -> None:
    declared = contract_section(_NODE_CONTRACT, "test_run_provenance")

    assert declared == {
        "environment_signals": list(_SIGNALS),
        "terminals": list(_TERMINALS),
        "traffic_class": "synthetic",
        "source_surface": "test_run",
    }
