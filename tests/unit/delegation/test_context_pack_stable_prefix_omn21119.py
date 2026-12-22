# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21119: nothing per-request precedes the context pack on the outbound request.

Two calls of one task class, with one deliverable contract and one pack, must be
byte-identical from the start of the request through the end of the pack's last
stable block. The requests here are the ones the delegation orchestrator really
emits: the inference intent of ``handle_routing_decision``.

``code_generation`` declares ``prompt_shape: facts_first``, so facts computed
from each request are stated in its user turn. They belong to the caller's
prompt, after the pack.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import NAMESPACE_DNS, uuid4, uuid5

import pytest

from omnimarket.delegation.acceptance_directives import state_prompt_for_task_class
from omnimarket.nodes.node_context_pack_render_compute.handlers.handler_context_pack_render import (
    HandlerContextPackRender,
    is_stable_factor,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_intent import (
    ModelInferenceIntent,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from tests.nodes.node_context_pack_render_compute.conftest import (
    Fixture,
    identity,
    pack,
)

pytestmark = pytest.mark.unit

_LAST_STABLE_BLOCK = "## INVARIANTS\n- INV-1 topics are declared in contract.yaml."
_STABLE_PACK = f"## LEGEND\nStable blocks come first.\n\n{_LAST_STABLE_BLOCK}"
_PACK = f"{_STABLE_PACK}\n\n## IDENTITY\ncandidate_id: "

_PROMPT_A = (
    "Write a Python function add(a, b). It must return an int. Do not print anything."
)
_PROMPT_B = (
    "Write a Python function slugify(title).\n"
    "- it must lowercase the title\n"
    "- it should only keep letters and digits\n"
    "- never raise on an empty string\n"
    "Return at most 80 characters."
)


def _outbound(task_type: str, prompt: str, context_pack: str) -> tuple[str, str]:
    """Return the (system, user) turns of the first inference intent."""
    handler = HandlerDelegationWorkflow(workflows={})
    cid = uuid4()
    handler.handle_delegation_request(
        ModelDelegationRequest.model_validate(
            {
                "prompt": prompt,
                "task_type": task_type,
                "correlation_id": cid,
                "emitted_at": datetime.now(UTC),
                "context_pack": context_pack,
                "context_pack_hash": "sha256:fixture" if context_pack else "",
            }
        )
    )
    intents = handler.handle_routing_decision(
        ModelRoutingDecision(
            correlation_id=cid,
            task_type=task_type,
            selected_model="fixture-model",
            selected_backend_id=uuid5(
                NAMESPACE_DNS, "omninode.ai/backends/local-coder"
            ),
            endpoint_url="http://model.invalid:8000",
            cost_tier="low",
            tier_name="local",
            max_context_tokens=65536,
            max_tokens=65536,
            system_prompt="You are a code generation assistant.",
            rationale="fixture route",
        )
    )
    (intent,) = intents
    assert isinstance(intent, ModelInferenceIntent)
    return intent.system_prompt, intent.prompt


def _through_last_stable_block(system: str, user: str) -> tuple[str, str]:
    assert _LAST_STABLE_BLOCK in user
    end = user.index(_LAST_STABLE_BLOCK) + len(_LAST_STABLE_BLOCK)
    return system, user[:end]


def test_the_fixture_prompts_state_different_facts() -> None:
    """Positive control: the class states facts, and they differ per prompt."""
    stated_a = state_prompt_for_task_class(
        prompt=_PROMPT_A, task_class="code_generation"
    )
    stated_b = state_prompt_for_task_class(
        prompt=_PROMPT_B, task_class="code_generation"
    )
    assert stated_a != _PROMPT_A
    assert stated_b != _PROMPT_B
    assert stated_a.removesuffix(_PROMPT_A) != stated_b.removesuffix(_PROMPT_B)


@pytest.mark.parametrize("task_type", ["code_generation", "test"])
def test_requests_are_identical_through_the_last_stable_block(task_type: str) -> None:
    first = _outbound(task_type, _PROMPT_A, _PACK + "one")
    second = _outbound(task_type, _PROMPT_B, _PACK + "two")

    assert _through_last_stable_block(*first) == _through_last_stable_block(*second)
    assert first[1] != second[1]


def test_stated_facts_follow_the_pack_and_describe_the_caller_prompt_only() -> None:
    _, user = _outbound("code_generation", _PROMPT_A, _PACK + "one")
    stated = state_prompt_for_task_class(prompt=_PROMPT_A, task_class="code_generation")

    assert f"{_PACK}one\n\n{stated}" in user


def test_a_request_with_no_pack_is_stated_as_before() -> None:
    _, user = _outbound("code_generation", _PROMPT_A, "")
    stated = state_prompt_for_task_class(prompt=_PROMPT_A, task_class="code_generation")

    assert stated in user
    assert "## LEGEND" not in user


def test_two_builds_of_one_rendered_pack_share_the_request_through_the_stable_blocks() -> (
    None
):
    """The same stable sources, built twice by the real renderer."""
    fixture = Fixture()
    chunks = (
        fixture.lane_rules,
        fixture.invariant,
        fixture.ruling,
        fixture.open_work,
        fixture.words,
    )
    stable = [c.content for c in chunks if is_stable_factor(c.factor)]
    assert stable
    builds = (
        ("cand-first", "2026-10-15T14:14:59Z"),
        ("cand-second", "2026-10-16T09:00:00Z"),
    )
    requests = []
    for (candidate_id, generated_at), prompt in zip(
        builds, (_PROMPT_A, _PROMPT_B), strict=True
    ):
        rendered = HandlerContextPackRender().handle(
            fixture.request(
                pack=pack(chunks, generated_at=generated_at),
                identity=identity(candidate_id=candidate_id),
            )
        )
        text = "\n\n".join(message.text for message in rendered.messages)
        requests.append(_outbound("code_generation", prompt, text))

    spans = []
    for (system, user), (candidate_id, generated_at) in zip(
        requests, builds, strict=True
    ):
        end = max(
            user.index(content.strip()) + len(content.strip()) for content in stable
        )
        assert candidate_id not in user[:end]
        assert generated_at not in user[:end]
        assert candidate_id in user[end:]
        spans.append((system, user[:end]))

    assert spans[0] == spans[1]
