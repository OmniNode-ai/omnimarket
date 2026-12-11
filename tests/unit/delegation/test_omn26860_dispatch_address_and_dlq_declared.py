# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26860 -- a failing consume boundary has an address and a dead-letter sink.

On the dev runtime, ``NodeLogPersistenceEffect`` consuming the delegate skill's
terminal events logged, per failed record, both::

    Boundary failure terminal suppressed: no unambiguous declared address to answer at
    Projection handler NodeLogPersistenceEffect has NO DLQ topic declared

The contract declared only its success terminal and no ``dlq_topics``. The
runtime answers a failed EVENT consumption only at exactly one declared failure
terminal (``_resolve_boundary_terminal_answer_topic``), and routes to the
platform quarantine sink when ``event_bus.dlq_topics`` is empty. Both are read
here through the runtime's own readers, never a transcription.

Exemplar: tests/unit/delegation/test_omn17445_effect_and_gate_failure_terminals.py
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from omnibase_infra.runtime.auto_wiring.handler_wiring import (
    _resolve_boundary_terminal_answer_topic,
)
from omnibase_infra.runtime.contract_terminal_events import (
    declared_failure_terminal_topics,
    extract_terminal_event_topics,
)

_NODES = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "nodes"
_LOG_PERSISTENCE = _NODES / "node_log_persistence_effect" / "contract.yaml"
_DELEGATE_SKILL = _NODES / "node_delegate_skill_orchestrator" / "contract.yaml"
_CONTRACTS = (_LOG_PERSISTENCE, _DELEGATE_SKILL)


def _load(path: Path) -> dict[str, object]:
    raw = yaml.safe_load(path.read_text())
    assert isinstance(raw, dict)
    return raw


def _failure_terminals(path: Path) -> tuple[str, ...]:
    raw = _load(path)
    success = extract_terminal_event_topics(raw)[0]
    event_bus = raw["event_bus"]
    assert isinstance(event_bus, dict)
    return declared_failure_terminal_topics(
        path,
        success_topic=success,
        publishable_topics=event_bus["publish_topics"],
    )


@pytest.mark.unit
@pytest.mark.parametrize("path", _CONTRACTS, ids=lambda p: p.parent.name)
def test_every_subscribed_topic_has_one_unambiguous_answer_address(path: Path) -> None:
    raw = _load(path)
    event_bus = raw["event_bus"]
    assert isinstance(event_bus, dict)
    failure_terminals = _failure_terminals(path)
    assert len(failure_terminals) == 1, failure_terminals
    success = extract_terminal_event_topics(raw)[0]
    for topic in event_bus["subscribe_topics"]:
        resolved = _resolve_boundary_terminal_answer_topic(
            failure_terminal_topics=failure_terminals,
            terminal_answer_topic=success,
            consumed_topic=topic,
        )
        assert resolved == failure_terminals[0], topic


@pytest.mark.unit
def test_log_persistence_declares_a_dead_letter_topic() -> None:
    path = _LOG_PERSISTENCE
    event_bus = _load(path)["event_bus"]
    assert isinstance(event_bus, dict)
    dlq_topics = event_bus.get("dlq_topics")
    assert isinstance(dlq_topics, list), path.parent.name
    assert dlq_topics, path.parent.name
    for topic in dlq_topics:
        assert topic.startswith("onex.dlq.omnimarket."), topic


@pytest.mark.unit
def test_log_persistence_failure_terminal_is_a_declared_external_sink() -> None:
    raw = _load(_LOG_PERSISTENCE)
    (failure,) = _failure_terminals(_LOG_PERSISTENCE)
    assert failure in raw["externally_consumed_topics"]
