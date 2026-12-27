# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 AC201: with keys for several providers, a follow-up finds the one that answered.

Failure modes:
  N1  the provider that is asked first did not give the answers, and the run ends there,
      although the one that gave them is set up as well.
  N2  on the way to it another provider is asked.
  N3  it fails, and the follow-up goes on to the others.
  N4  none of them gave the answers, and somebody is asked all the same.
  N5  a long task is split, and a part that failed goes to the next provider, together
      with the answers before it.
  N6  the provider that gave the answers was asked and stayed silent, and the run says
      that nobody could be asked, because the providers after it were passed over.
  N7  the follow-up is longer than the settings allow for the model that gave the answers,
      so nobody was asked, and the run does not say so: the typed text would be lost.
  N8  the provider that gave the answers has no quota left, the others were passed over for
      the answers, and the run names the quota only: that the task can go to the others
      without its + is not said, and the typed text would be lost.
  N9  the limit is measured on the typed words alone, so the model gets more than its
      settings allow as soon as earlier answers or a chosen file go along.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from omnibase_infra.errors import ProtocolConfigurationError

from omnimarket.enums.enum_secret_source import EnumSecretSource
from omnimarket.handlers import task_context
from omnimarket.handlers.task_context import (
    STAYS,
    ChosenFile,
    Exchange,
    TaskContext,
    server_in,
)
from omnimarket.inference.local_byok_credential_adapter import (
    register_local_byok_credential,
)
from omnimarket.models.delegation.model_size_band import EnumSizeBand
from omnimarket.models.delegation.wire.model_quality_gate import (
    ModelQualityGateResult,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    port_local_delegation_dispatch,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from omnimarket.nodes.node_llm_delegation_call_effect import (
    ModelLlmDelegationCallResult,
)
from tests.unit.nodes.node_delegate_skill_orchestrator.test_local_dispatch_escalation_omn13849 import (
    _install_ladder,
)

pytestmark = pytest.mark.unit

BEFORE = Exchange(
    "What does add do?", "It adds two numbers, a marker word being fennelwick."
)
PROVIDERS = ("openai", "openrouter", "gemini")


class _Silent:
    """No provider answers in time, so a run goes on to all that it may ask."""

    answer = ""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.said: list[str] = []

    def __call__(self, request: Any) -> ModelLlmDelegationCallResult:
        self.asked.append(server_in(str(request.endpoint_ref)))
        self.said.append(str(request))
        if self.answer:
            return ModelLlmDelegationCallResult(
                request_id=request.request_id,
                success=True,
                content=self.answer,
                secret_source=EnumSecretSource.LOCAL_STORE,
                secret_ref=request.secret_ref,
            )
        return ModelLlmDelegationCallResult(
            request_id=request.request_id,
            success=False,
            failure_class="timeout",
            error_message="no answer in time",
            secret_source=EnumSecretSource.LOCAL_STORE,
            secret_ref=request.secret_ref,
        )


@pytest.fixture(autouse=True)
def store(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        "omnimarket.inference.local_byok_credential_adapter.default_evidence_db_path",
        lambda: tmp_path / "store" / "delegation.sqlite",
    )


@pytest.fixture
def keys(store: None) -> None:
    for provider in PROVIDERS:
        register_local_byok_credential(
            provider,
            f"the key of this test for {provider}",
            models=(f"model-of-{provider}",),
        )


async def _no_wait(_seconds: float) -> None:
    """A run waits a while before it asks a silent provider again."""


async def _run(
    monkeypatch: pytest.MonkeyPatch,
    providers: _Silent,
    context: TaskContext,
    prompt: str = "Say it in fewer words.",
    task_type: str = "research",
) -> dict[str, object]:
    monkeypatch.setattr(task_context, "given", lambda: context)
    port = LocalDelegationDispatchPort(
        effect_handler=providers, effect_process_boundary=False, sleep=_no_wait
    )
    return await port.dispatch(
        prompt=prompt,
        task_type=task_type,
        correlation_id=uuid4(),
        max_tokens=None,
        source_file_path=None,
        source_session_id=None,
        wait=True,
        execution_timeout_seconds=120,
        terminal_delivery_margin_seconds=10,
        quality_contract_mode="extend_task_class",
        acceptance_criteria=(),
        tenant_id=None,
    )


async def test_ac201_the_provider_that_answered_gets_the_follow_up(
    monkeypatch: pytest.MonkeyPatch, keys: None
) -> None:
    """N1, N2, N3, N6: wherever it stands in the order."""
    everyone = _Silent()
    await _run(monkeypatch, everyone, TaskContext())
    order = list(dict.fromkeys(everyone.asked))
    assert len(order) == len(PROVIDERS), "a task alone may go to each of them"
    for one in order:
        providers = _Silent()
        before = TaskContext(earlier=(BEFORE,), answered_at=one)
        ended = await _run(monkeypatch, providers, before)
        assert ended["error_message"] == "no answer in time", one
        assert set(providers.asked) == {one}
        assert all(BEFORE.answer in said for said in providers.said)


async def test_ac201_none_of_several_providers_gets_what_another_said(
    monkeypatch: pytest.MonkeyPatch, keys: None
) -> None:
    """N4."""
    before = TaskContext(earlier=(BEFORE,), answered_at="elsewhere.example.test")
    providers = _Silent()
    with pytest.raises(ProtocolConfigurationError, match=STAYS):
        await _run(monkeypatch, providers, before)
    assert not providers.asked


async def test_ac201_the_provider_that_answered_has_no_quota_left(
    monkeypatch: pytest.MonkeyPatch, keys: None
) -> None:
    """N8: it stands last. The control is the same task without the answers."""
    everyone = _Silent()
    await _run(monkeypatch, everyone, TaskContext())
    *others, last = dict.fromkeys(everyone.asked)
    empty = SimpleNamespace(
        disposition="quota", provider_id="p", blocked_until="later", reason="used up"
    )
    monkeypatch.setattr(
        port_local_delegation_dispatch,
        "quota_block_for_backend",
        lambda _state, *, endpoint_url, **_: (
            empty if server_in(str(endpoint_url)) == last else None
        ),
    )
    alone = _Silent()
    await _run(monkeypatch, alone, TaskContext())
    assert set(alone.asked) == set(others)
    providers = _Silent()
    before = TaskContext(earlier=(BEFORE,), answered_at=last)
    with pytest.raises(ProtocolConfigurationError, match=STAYS):
        await _run(monkeypatch, providers, before)
    assert not providers.asked


async def test_ac201_a_follow_up_that_was_sent_to_nobody_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """N7: the control is the same follow-up without a limit in the settings."""
    before = TaskContext(earlier=(BEFORE,), answered_at="local.example")
    _install_ladder(monkeypatch, max_escalations=2)
    for limit, asked, said in (
        (None, {"local.example"}, "no answer in time"),
        (1, set(), STAYS),
    ):
        monkeypatch.setattr(
            port_local_delegation_dispatch,
            "resolve_backend_grounding_budget",
            lambda _backend, _task_type, limit=limit: limit,
        )
        providers = _Silent()
        ended = await _run(monkeypatch, providers, before)
        assert set(providers.asked) == asked
        assert said in str(ended["error_message"]), limit


@pytest.mark.parametrize(
    "beside",
    [
        TaskContext(
            earlier=(Exchange("Why?", "So. " * 900),), answered_at="local.example"
        ),
        TaskContext(files=(ChosenFile("long.txt", "So. " * 900),)),
    ],
    ids=["an earlier answer", "a chosen file"],
)
async def test_ac201_what_goes_along_counts_for_the_limit(
    monkeypatch: pytest.MonkeyPatch, beside: TaskContext
) -> None:
    """N9: the control is a limit that all of it fits in."""
    _install_ladder(monkeypatch, max_escalations=0)
    for limit, asked in ((5000, {"local.example"}), (500, set())):
        monkeypatch.setattr(
            port_local_delegation_dispatch,
            "resolve_backend_grounding_budget",
            lambda _backend, _task_type, limit=limit: limit,
        )
        providers = _Silent()
        await _run(monkeypatch, providers, beside)
        assert set(providers.asked) == asked, limit


async def test_ac201_a_part_of_a_task_goes_to_no_other_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """N5: an own model answered, a provider is next; the control is the same task
    without answers before it."""
    _install_ladder(monkeypatch, max_escalations=0)

    async def refused(_port: object, **asked: Any) -> ModelQualityGateResult:
        return ModelQualityGateResult(
            correlation_id=asked["correlation_id"],
            passed=False,
            fail_category="rubric_failed",
            quality_score=0.1,
            failure_reasons=("the rubric of this test",),
        )

    monkeypatch.setattr(LocalDelegationDispatchPort, "_evaluate_quality_gate", refused)
    monkeypatch.setattr(
        port_local_delegation_dispatch,
        "_measured_size_band",
        lambda **_: EnumSizeBand.L,
    )
    parts = "".join(
        f"# Part {n}\n\nWhat part {n} is about, in a line of its own.\n\n"
        for n in (1, 2)
    )
    asked = {}
    for name, before in (
        ("alone", TaskContext()),
        ("follow-up", TaskContext(earlier=(BEFORE,), answered_at="local.example")),
    ):
        providers = _Silent()
        providers.answer = "### ANSWER\nOne part of the document."
        await _run(monkeypatch, providers, before, parts, "document")
        asked[name] = providers.asked
    assert len(set(asked["alone"])) > 1, "a part goes to a second provider"
    assert set(asked["follow-up"]) == {"local.example"}
