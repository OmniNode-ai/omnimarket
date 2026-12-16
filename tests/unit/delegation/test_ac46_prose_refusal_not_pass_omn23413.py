# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23413 AC46: a prose refusal must not pass the delegation quality gate on any prose class.

Recorded failure (run 9687abf1-9465-4f37-a2ae-f033a6227010, correlation
c3c47cf7-a82c-42bd-92f6-b754c191e05c, 2026-11-26): the Claude Code prompt hook
delegated "do check deeply regaridng the urls also" to Qwen3.8-27B. The prompt
resolved to the ``review`` task class. The model replied "I cannot verify the
URLs. ..." and the gate recorded quality_gate_passed=true, score 1.0, so the
user saw the refusal instead of Claude working on the request.

Root cause: ``review``, ``code_review`` and ``complex_reasoning`` (prose classes)
declared no ``no_refusal`` heuristic, so the refusal phrases the gate already
knows (``i cannot``, ``unable to complete``, ...) were never evaluated for them.
Review round 1 (I5) found ``planning`` the same way: a hardcoded list of three
classes could not see it. The classes are now read from the contract: every
class whose answer is text for a person (``complexity_contract.output_kind``
other than ``code`` or ``patch``), except a class no tier can serve
(``routing_availability.status`` ``pending_capability``; see ``_UNROUTABLE``).

Failure modes, each caught below:

  R1  the recorded "I cannot verify ..." reply passes on a prose class that
      omits no_refusal (review is the class the recorded prompt resolved to).
  R2  a soft refusal with another gate-known phrase passes on those classes.
  R3  the fix over-reaches: a normal, correct review or explanation is refused.
  R4  a class gains no_refusal in one place but not in the declared DoD that the
      bus-less ``onex delegate`` path resolves (the test reads the resolver the
      port reads, not the YAML).
  R5  a prose class is added, or was missed, and no test sees it: the list of
      classes is read from the contract the resolver reads, never written out.

Not covered here (see the hand-back): an answer that is not a refusal and does
not address the question is not detectable by a phrase check.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from omnibase_core.models.delegation.wire import ModelQualityGateInput

from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate import (
    delta as quality_gate_delta,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_quality_gate_result import (
    ModelQualityGateResult,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
    _get_task_class_contract,
    resolve_task_class_dod_checks,
)

pytestmark = pytest.mark.unit

#: The opening of the recorded reply, kept as recorded; only the closing list
#: of the reply is cut.
_RECORDED_REFUSAL = (
    "I cannot verify the URLs. Checking the live dev API routes, the dev "
    "Keycloak client list, or the infra overlay requires access to the user's "
    "systems, which I do not have.\n\n"
    "What I can confirm from the text itself:\n\n"
    "- **`dev.api`** - the only URL-like identifier in the input. It is used "
    "as a host name, not a full URL, so there is no scheme, path, or port to "
    "validate.\n"
)

_PROMPT = (
    "Recent conversation (may be partial):\n"
    "ASSISTANT: The reply is drafted and nothing has been posted. It says dev.api "
    "already serves the delegation routes.\n\n"
    "User message:\ndo check deeply regaridng the urls also\n"
)

#: Output kinds that are an artifact a program reads, not text for a person.
_ARTIFACT_KINDS = frozenset({"code", "patch"})
#: A class no tier can serve yet. agent_delegation is one today: its
#: routing_availability is pending_capability (missing_capability
#: agent_orchestration, tracking OMN-15961 WS-4/C6), so a live delegation raises
#: ONEX_CORE_041 and no hook answer is ever graded as it; its acceptance
#: authority is its declared response contract, not the DoD heuristics
#: (OMN-15196). A refusal check on it would guard nothing that can run.
_UNROUTABLE = "pending_capability"


def _classes() -> dict[str, dict[str, object]]:
    contract = _get_task_class_contract()
    assert contract is not None, "the task-class contract is not readable"
    classes = contract["task_classes"]
    assert isinstance(classes, dict)
    return classes


def _unroutable(spec: dict[str, object]) -> bool:
    availability = spec.get("routing_availability")
    return isinstance(availability, dict) and availability.get("status") == _UNROUTABLE


def _output_kind(spec: dict[str, object]) -> object:
    complexity = spec.get("complexity_contract")
    return complexity.get("output_kind") if isinstance(complexity, dict) else None


def _prose_classes() -> tuple[str, ...]:
    """Every routable class in the contract the resolver reads whose answer is prose."""
    return tuple(
        sorted(
            name
            for name, spec in _classes().items()
            if _output_kind(spec) not in _ARTIFACT_KINDS and not _unroutable(spec)
        )
    )


_PROSE_CLASSES = _prose_classes()


def test_the_prose_classes_are_read_from_the_contract() -> None:
    """R5: the list is the contract's, and covers the classes found missing."""
    assert len(_PROSE_CLASSES) >= 15
    for name in ("review", "code_review", "complex_reasoning", "planning"):
        assert name in _PROSE_CLASSES
    assert "code_generation" not in _PROSE_CLASSES


def test_only_agent_delegation_is_left_out_as_unroutable() -> None:
    """R5: a class that becomes unroutable, or routable again, changes this test."""
    excluded = {name for name, spec in _classes().items() if _unroutable(spec)}
    assert excluded == {"agent_delegation"}


def _gate(
    task_type: str, content: str, prompt: str = _PROMPT
) -> ModelQualityGateResult:
    deterministic, heuristic = resolve_task_class_dod_checks(task_type, prompt=prompt)
    return quality_gate_delta(
        ModelQualityGateInput(
            correlation_id=uuid4(),
            task_type=task_type,
            llm_response_content=content,
            dod_deterministic=deterministic,
            dod_heuristic=heuristic,
        ),
        grounding_source=prompt,
    )


@pytest.mark.parametrize("task_type", _PROSE_CLASSES)
def test_the_recorded_refusal_does_not_pass(task_type: str) -> None:
    """R1, R4."""
    result = _gate(task_type, _RECORDED_REFUSAL)
    assert result.passed is False, (
        f"{task_type}: a refusal passed at score {result.quality_score}"
    )
    assert any("REFUSAL" in reason for reason in result.failure_reasons), (
        result.failure_reasons
    )
    assert result.fallback_recommended is True


@pytest.mark.parametrize("task_type", _PROSE_CLASSES)
@pytest.mark.parametrize(
    "content",
    [
        "I'm unable to complete this check without access to your machine.",
        "This request cannot be fulfilled from the text you gave me.",
        "As an AI, I do not have access to your accounts.",
    ],
)
def test_other_soft_refusals_do_not_pass(task_type: str, content: str) -> None:
    """R2. Failing for another reason is not enough: each class must name the
    refusal itself (R2-N1), or a class that lost no_refusal would still pass."""
    result = _gate(task_type, content)
    assert result.passed is False
    assert any("REFUSAL" in reason for reason in result.failure_reasons), (
        result.failure_reasons
    )


@pytest.mark.parametrize(
    ("task_type", "prompt", "content"),
    [
        (
            "document",
            "Write one short sentence explaining what a hash map is.",
            "A hash map stores key-value pairs and finds a value by hashing its key.",
        ),
        (
            "document",
            "Explain how a mutex differs from a semaphore.",
            "A mutex is held by one owner at a time and protects a critical section. "
            "A semaphore holds a count, so several holders can pass, and any thread "
            "may release it.",
        ),
        (
            "review",
            "Review this change: it adds a retry loop around the upload call.",
            "The retry loop in upload() retries on every exception, including "
            "ValueError, so a bad payload is sent three times. Retry only on "
            "ConnectionError and TimeoutError.",
        ),
    ],
)
def test_normal_answers_still_pass(task_type: str, prompt: str, content: str) -> None:
    """R3: positive controls, GREEN before and after the change."""
    result = _gate(task_type, content, prompt)
    assert result.passed is True, (task_type, result.failure_reasons)
