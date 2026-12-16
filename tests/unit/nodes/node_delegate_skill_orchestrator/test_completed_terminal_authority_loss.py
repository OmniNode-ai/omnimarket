# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Formatting an accepted answer must survive a package refresh after publication."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path

import pytest

from omnimarket.delegation.deliverable_extraction import final_answer_text
from omnimarket.inference.task_class_authority import (
    _loaded_reasoning_preamble_policy,
    load_task_class_authority,
)
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillCompleted,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from tests.unit.nodes.node_delegate_skill_orchestrator.test_local_dispatch_escalation_omn13849 import (
    _install_ladder,
    _PerTierEffect,
)
from tests.unit.nodes.node_delegate_skill_orchestrator.test_local_gate_authority_loss import (
    _Publisher,
)

pytestmark = pytest.mark.unit


async def test_completed_receipt_survives_lost_authority_after_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_ladder(monkeypatch, max_escalations=2)
    effect = _PerTierEffect(pass_tiers=frozenset({"local"}))
    missing = tmp_path / "disappeared.yaml"

    class Publisher(_Publisher):
        def publish(
            self,
            *,
            topic: str,
            event_type: str,
            payload: Mapping[str, object],
            event_id: str,
            correlation_id: str | None = None,
            partition_key: str | None = None,
        ) -> bool:
            published = super().publish(
                topic=topic,
                event_type=event_type,
                payload=payload,
                event_id=event_id,
                correlation_id=correlation_id,
                partition_key=partition_key,
            )
            if event_type == "delegate_skill.completed":
                # The gate has passed and the SQLite projection is already durable.
                _loaded_reasoning_preamble_policy.cache_clear()
                monkeypatch.setattr(load_task_class_authority, "_default_path", missing)
            return published

    db = tmp_path / "evidence.sqlite"
    publisher = Publisher()
    port = LocalDelegationDispatchPort(
        effect_handler=effect,
        effect_process_boundary=False,
        evidence_db_path=db,
        run_step_publisher=publisher,
        terminal_publisher=publisher,
    )
    request = ModelDelegateSkillRequest(
        prompt="explain the tradeoff", task_type="research", source="codex"
    )
    terminal = await HandlerDelegateSkill(dispatch_port=port).handle(request)

    assert effect.calls == ["local"]
    assert isinstance(terminal, ModelDelegateSkillCompleted)
    assert terminal.quality_gate_passed
    assert terminal.response == effect._GOOD_RESEARCH.split("\n", 1)[1]
    assert str(missing) not in terminal.model_dump_json()
    (event,) = [
        e for e in publisher.published if e["event_type"] == "delegate_skill.completed"
    ]
    assert event["payload"]["correlation_id"] == str(terminal.correlation_id)
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute(
            "SELECT correlation_id, terminal_ok, tokens_input, tokens_output FROM delegation_events"
        ).fetchall() == [(str(terminal.correlation_id), 1, 11, 22)]


def test_formatting_fallback_retains_reasoning_boundaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    snapshot = load_task_class_authority()
    _loaded_reasoning_preamble_policy.cache_clear()
    monkeypatch.setattr(
        load_task_class_authority, "_default_path", tmp_path / "missing"
    )
    raw = "<think>unpublished draft</think>\n\n### ANSWER\n42"
    with pytest.raises(FileNotFoundError):
        final_answer_text(raw)
    answer, removed = final_answer_text(raw, formatting_fallback=snapshot)
    assert answer == "42"
    assert "unpublished draft" in removed
