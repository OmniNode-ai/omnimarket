# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The four findings of the independent AC97 review, replayed (OMN-26620 AC97).

F1  every local model skipped and no key: not recorded as handed to Claude.
F2  a key answers after the skips: the caller's result loses what was skipped.
F3  a malformed record: Models says Not tested while routing skips the model.
F4  an old failure with no server address follows a model to another server.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.handlers.model_catalog import shipped_pricing_index, stored_entries
from omnimarket.handlers.routing.delegation_backend_resolution import (
    ModelResolvedDelegationBackend,
    resolve_delegation_backend,
)
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillResponse,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from omnimarket.nodes.node_onex_setup_effect.cli_history import read_history
from tests.unit.cli.test_local_failed_skip_omn26620 import (
    _A,
    _B,
    _KEY_MODEL,
    _Effect,
    _key,
    _routed,
    _rows,
    _test_local,
    _two_models,
    pinned,
    state,
)
from tests.unit.cli.test_model_setup_local_url_omn21162 import (
    _OpenAICompatible,
    server,
)

pytestmark = pytest.mark.unit

__all__ = ["pinned", "server", "state"]


def _delegate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, effect: _Effect
) -> tuple[ModelDelegateSkillResponse, Path]:
    """One unpinned run as ``onex delegate`` returns it: handler over the port."""

    def ladder(
        self: LocalDelegationDispatchPort, task_type: str, **_: Any
    ) -> ModelResolvedDelegationBackend:
        del self
        return resolve_delegation_backend(task_type, backend_id="local-url")

    monkeypatch.setattr(LocalDelegationDispatchPort, "_resolve_initial_backend", ladder)
    evidence = tmp_path / "evidence.sqlite"
    handler = HandlerDelegateSkill(
        object(),
        dispatch_port=LocalDelegationDispatchPort(
            effect_handler=effect,
            evidence_db_path=evidence,
            effect_process_boundary=False,
        ),
    )
    terminal = asyncio.run(
        handler.handle(
            ModelDelegateSkillRequest(
                prompt="explain the tradeoff",
                task_type="research",
                source="claude-code",
                correlation_id=uuid4(),
            )
        )
    )
    return terminal, evidence


def test_nothing_left_is_a_handoff_to_claude(
    server: str, pinned: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """F1."""
    _two_models(server)
    _test_local(pinned, "local-url", "local-url-2")
    # Amended 2026-12-24 (OMN-26620 AC211): nobody else can answer, so both are asked
    # again at once. They are still off.
    monkeypatch.setattr(_OpenAICompatible, "do_GET", lambda it: it.send_error(503))
    effect = _Effect()
    terminal, evidence = _delegate(monkeypatch, tmp_path, effect)
    assert effect.calls == []
    assert terminal.terminal_failure_cause is not None
    assert terminal.terminal_failure_cause.value == "returned_to_caller", terminal
    assert terminal.terminal_failure_reason == "no_rung_reachable"
    assert terminal.attempts_count == 0
    assert terminal.attempts == []
    # The task stays in the history, as one that was not answered.
    assert [t.ok for t in read_history(evidence)] == [False]
    # Amended 2026-12-07 (OMN-26620, operator ruling "Notes out of 0.0.3"): the
    # skipped-model notes are no longer on the caller's terminal.


def test_a_key_answer_still_says_what_was_skipped(
    server: str, pinned: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """F2: the key answer still runs after both local models are skipped.

    Amended 2026-12-07 (OMN-26620, operator ruling "Notes out of 0.0.3"): the
    JSON the caller receives no longer names the skipped models.
    """
    _two_models(server)
    _key()
    _test_local(pinned, "local-url", "local-url-2")
    effect = _Effect()
    terminal, _ = _delegate(monkeypatch, tmp_path, effect)
    assert effect.calls == [_KEY_MODEL]
    printed = terminal.model_dump_json()
    assert "local_model_notes" not in printed, printed


def _page_failed() -> set[str]:
    entries = stored_entries(
        _rows(),
        index=shipped_pricing_index(),
        deployment_of=lambda _: "local",
        label_of=lambda provider, _: provider,
    )
    return {e.model_id for e in entries if e.status == "failed"}


def _edit(state: Path, change: Any) -> None:
    path = state / "model_tests.json"
    data = json.loads(path.read_text("utf-8"))
    change(data["local:local-url"])
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize(
    "change",
    [
        lambda record: record.pop("tested_at"),
        lambda record: record.pop("provider"),
        lambda record: record.update(extra="field"),
    ],
)
def test_page_and_routing_read_a_malformed_record_alike(
    server: str, pinned: Any, state: Path, change: Any
) -> None:
    """F3: an unreadable record stays routable, and the page agrees."""
    _two_models(server)
    _test_local(pinned, "local-url")
    _edit(state, change)
    assert _routed() == [_A, _B]
    assert _page_failed() == set()


def test_a_failure_with_no_server_does_not_follow_the_model(
    server: str, pinned: Any, state: Path
) -> None:
    """F4: it cannot be tied to this server, so it skips nothing here."""
    _two_models(server)
    _test_local(pinned, "local-url")
    _edit(state, lambda record: record.pop("endpoint"))
    assert _routed() == [_A, _B]
    assert _page_failed() == set()


def test_a_failed_test_keeps_its_exact_time(
    server: str, pinned: Any, state: Path
) -> None:
    """Point 7 review, finding 5: the first failure is not rounded down."""
    _two_models(server)
    _test_local(pinned, "local-url")
    record = json.loads((state / "model_tests.json").read_text("utf-8"))
    assert "." in record["local:local-url"]["tested_at"]
