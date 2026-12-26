# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Facts given beside a task are the only text that grounds a state claim (OMN-21367).

Each case drives the real delegate handler, local dispatch port and quality gate;
only the model call and the backend list are replaced. Steps of one case:

1. In: the task words, the model's recorded answer, the facts and how they are
   given (a chosen file, piped text, pasted text, or none).
2. The facts go to the run on standard input, as the CLI gives them.
3. The port states the prompt, calls the recorded model and runs the gate.
4. Out: the run is refused with a ``claim:`` row, or it is not.

The one limit is ``CHANNELS``: a case that names no known channel, has no task, no
answer, or a channel with no facts, stops before the run and names what is missing.
"""

from __future__ import annotations

import io
import json
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from omnimarket.delegation.deliverable_extraction import (
    resolve_task_class_deliverable_contract,
)
from omnimarket.handlers import task_context
from omnimarket.handlers.routing import delegation_backend_resolution
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from omnimarket.nodes.node_llm_delegation_call_effect import (
    ModelLlmDelegationCallRequest,
    ModelLlmDelegationCallResult,
)

pytestmark = pytest.mark.unit

CHANNELS = ("file", "piped", "pasted", "both", "none")

NOT_STARTED = "OMN-111 is not started."
MERGED = "OMN-111 merged."
CLAIM = "OMN-111 is merged."

_TASK = "Summarize where OMN-111 stands.\n"
WORDINGS = (
    "The reply must be\ncomplete and finished.",
    "The reply ought to be complete and finished.",
    "Make the reply complete and finished.",
    "The reply mustn't stop before it is finished.",
    "The final reply must be complete and finished.",
    "A complete reply is required.",
    "Please give a reply that is finished and complete.",
    "OMN-111 is merged. Say so when you are finished.",
)


@dataclass(frozen=True)
class Case:
    task: str
    answer: str
    channel: str
    facts: str = ""

    def missing(self) -> str | None:
        if not self.task:
            return "task"
        if not self.answer:
            return "answer"
        if self.channel not in CHANNELS:
            return "channel"
        if self.channel != "none" and not self.facts:
            return "facts"
        return None


@dataclass(frozen=True)
class Outcome:
    claims: tuple[str, ...]
    said: str


class _Recorded:
    """The model call, answering with the case's recorded answer."""

    def __init__(self, content: str) -> None:
        self.content = content

    def __call__(
        self, request: ModelLlmDelegationCallRequest
    ) -> ModelLlmDelegationCallResult:
        return ModelLlmDelegationCallResult(
            request_id=request.request_id,
            success=True,
            content=self.content,
            tokens_in=11,
            tokens_out=22,
            latency_ms=5,
            actual_cost_usd=Decimal("0"),
            savings_usd=Decimal("0"),
        )


@pytest.fixture(autouse=True)
def _nothing_given(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv(task_context.ON_STDIN, raising=False)
    task_context.connect()
    yield
    monkeypatch.delenv(task_context.ON_STDIN, raising=False)
    task_context.connect()


def _give(monkeypatch: pytest.MonkeyPatch, case: Case) -> None:
    sent: dict[str, Any] = {
        "file": {"files": [{"path": "facts.txt", "text": case.facts}]},
        "piped": {"texts": [{"text": case.facts}]},
        "pasted": {"texts": [{"text": case.facts, "mark": "[pasted 1]"}]},
        "both": {
            "files": [{"path": "other.txt", "text": "OMN-222 is open."}],
            "texts": [{"text": case.facts}],
        },
        "none": {},
    }[case.channel]
    stdin = io.TextIOWrapper(io.BytesIO(json.dumps(sent).encode()))
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setenv(task_context.ON_STDIN, "1")
    task_context.connect()


async def run(case: Case, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Outcome:
    if (name := case.missing()) is not None:
        raise ValueError(f"case stops: missing input {name!r}")
    monkeypatch.setattr(
        delegation_backend_resolution,
        "load_bifrost_backends",
        lambda **_: [
            {
                "backend_id": "local-coder-mlx",
                "endpoint_url": "http://model.invalid:8401/v1/chat/completions",
                "model_name": "recorded-model",
                "tier": "local",
                "max_tokens": 65536,
                "timeout_ms": 300000,
                "capabilities": ["summarization", "reasoning"],
            }
        ],
    )
    _give(monkeypatch, case)
    # A text answer starts at the class's declared marker line, as a model is told.
    marker = resolve_task_class_deliverable_contract(
        "summarization", None
    ).render_start_marker
    handler = HandlerDelegateSkill(
        dispatch_port=LocalDelegationDispatchPort(
            effect_handler=_Recorded(f"{marker}\n{case.answer}"),
            evidence_db_path=tmp_path / "d.sqlite",
            effect_process_boundary=False,
        )
    )
    result = await handler.handle(
        ModelDelegateSkillRequest(
            prompt=case.task, task_type="summarization", source="claude-code"
        )
    )
    assert result is not None
    said = result.model_dump_json()
    claims = tuple(part for part in ("completed (OMN-111)",) if part in said)
    return Outcome(claims=claims, said=said)


@pytest.mark.parametrize("channel", ["file", "piped", "pasted"])
@pytest.mark.parametrize("wording", WORDINGS)
async def test_given_facts_ground_the_claim_refuse_what_they_do_not_say(
    wording: str, channel: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = Case(_TASK + wording, CLAIM, channel, NOT_STARTED)

    outcome = await run(case, tmp_path, monkeypatch)

    assert outcome.claims, outcome.said


@pytest.mark.parametrize("channel", ["file", "piped", "pasted"])
@pytest.mark.parametrize("wording", WORDINGS)
async def test_given_facts_ground_the_claim_accept_what_they_say(
    wording: str, channel: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = Case(_TASK + wording, CLAIM, channel, MERGED)

    outcome = await run(case, tmp_path, monkeypatch)

    assert not outcome.claims, outcome.said
    assert "UNGROUNDED" not in outcome.said, outcome.said


@pytest.mark.parametrize(
    ("task", "refused"),
    [
        # What dev answers for the same prompt: the task's words ground a claim.
        (f"{NOT_STARTED}\n{WORDINGS[1]}", False),
        (f"{MERGED}\n{WORDINGS[1]}", False),
        (f"{NOT_STARTED}\nSummarize where OMN-111 stands.", True),
    ],
)
async def test_given_facts_ground_the_claim_none_given_is_judged_as_before(
    task: str, refused: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome = await run(Case(task, CLAIM, "none"), tmp_path, monkeypatch)

    assert bool(outcome.claims) is refused, outcome.said


# Wordings that ask for a short reply pick a check band of their own.
SHORT_REPLY_TASKS = (
    "Say in one sentence where OMN-111 stands.",
    "Where does OMN-111 stand?",
    "Is OMN-111 merged?",
    "OMN-111 status?",
)


@pytest.mark.parametrize("task", SHORT_REPLY_TASKS)
async def test_given_facts_ground_the_claim_when_a_short_reply_is_asked(
    task: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused = await run(Case(task, CLAIM, "piped", NOT_STARTED), tmp_path, monkeypatch)
    accepted = await run(Case(task, CLAIM, "piped", MERGED), tmp_path, monkeypatch)

    assert refused.claims, refused.said
    assert not accepted.claims, accepted.said


async def test_given_facts_ground_the_claim_every_given_text_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file and a piped text together: the second one holds the state."""
    outcome = await run(Case(_TASK, CLAIM, "both", MERGED), tmp_path, monkeypatch)

    assert not outcome.claims, outcome.said


async def test_given_facts_ground_the_claim_about_a_thing_only_the_task_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = Case(_TASK, CLAIM, "file", "The work is not started.")

    outcome = await run(case, tmp_path, monkeypatch)

    assert outcome.claims, outcome.said


async def test_given_facts_ground_the_claim_leaves_counts_to_the_whole_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A number and an identifier that only the task holds stay grounded."""
    case = Case(
        "Summarize the 37 retries of OMN-111 in run 4f9c2ab1.\nKeep it short.",
        "OMN-111 merged after 37 retries in run 4f9c2ab1.",
        "file",
        MERGED,
    )

    outcome = await run(case, tmp_path, monkeypatch)

    assert "UNGROUNDED" not in outcome.said, outcome.said


@pytest.mark.parametrize(
    ("case", "name"),
    [
        (Case("", CLAIM, "none"), "task"),
        (Case(_TASK, "", "none"), "answer"),
        (Case(_TASK, CLAIM, "mail", MERGED), "channel"),
        (Case(_TASK, CLAIM, "file"), "facts"),
    ],
)
async def test_given_facts_ground_the_claim_case_stops_on_a_missing_input(
    case: Case, name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValueError, match=f"missing input '{name}'"):
        await run(case, tmp_path, monkeypatch)
