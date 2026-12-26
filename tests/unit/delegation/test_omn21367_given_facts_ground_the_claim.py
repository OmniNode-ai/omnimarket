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
from uuid import uuid4

import pytest

from omnimarket.delegation.content_grounding import (
    evaluate_claim_grounding,
    resolve_claim_grounding_policy,
)
from omnimarket.delegation.deliverable_extraction import (
    resolve_task_class_deliverable_contract,
)
from omnimarket.handlers import task_context
from omnimarket.handlers.routing import delegation_backend_resolution
from omnimarket.inference.task_class_authority import (
    _delegation_task_class_authority,
    resolve_quality_rule,
)
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    port_local_delegation_dispatch,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_claim_grounding import (
    ModelClaimGroundingPolicy,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
    resolve_task_class_dod_checks,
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
        self.sent: list[str] = []

    def __call__(
        self, request: ModelLlmDelegationCallRequest
    ) -> ModelLlmDelegationCallResult:
        self.sent.append(request.model_dump_json())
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


async def run(
    case: Case,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    task_class: str = "summarization",
    model: _Recorded | None = None,
) -> Outcome:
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
        task_class, None
    ).render_start_marker
    handler = HandlerDelegateSkill(
        dispatch_port=LocalDelegationDispatchPort(
            effect_handler=_Recorded(f"{marker}\n{case.answer}")
            if model is None
            else model,
            evidence_db_path=tmp_path / "d.sqlite",
            effect_process_boundary=False,
        )
    )
    result = await handler.handle(
        ModelDelegateSkillRequest(
            prompt=case.task, task_type=task_class, source="claude-code"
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


# Every task class, by the output kind its class file declares.
PROSE_CLASSES = (
    "brief_drafting",
    "code_review",
    "complex_reasoning",
    "context_compaction",
    "context_selection",
    "document",
    "documentation",
    "escalation",
    "evidence_comment",
    "extraction_proposer",
    "reasoning",
    "research",
    "review",
    "summarization",
    "tail_summary",
)
OTHER_CLASSES = (
    "agent_delegation",
    "code_generation",
    "planning",
    "refactor",
    "test",
    "validator_generation",
)
REFUSAL = 'completed (OMN-111) in "OMN-111 is merged'


async def _gate(
    task_class: str,
    task: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: Case | None = None,
) -> tuple[tuple[str, ...], str]:
    """The port's own gate step: the checks it hands the gate, and what the gate says."""
    if case is not None:
        _give(monkeypatch, case)
    handed: list[tuple[str, ...]] = []
    real = port_local_delegation_dispatch.evaluate_quality_gate

    def _seen(gate_input: Any, **kwargs: Any) -> Any:
        handed.append(gate_input.dod_heuristic)
        return real(gate_input, **kwargs)

    monkeypatch.setattr(port_local_delegation_dispatch, "evaluate_quality_gate", _seen)
    port = LocalDelegationDispatchPort(
        effect_handler=_Recorded(CLAIM),
        evidence_db_path=tmp_path / "d.sqlite",
        effect_process_boundary=False,
    )
    result = await port._evaluate_quality_gate(
        correlation_id=uuid4(),
        task_type=task_class,
        prompt=task,
        content=CLAIM,
        quality_contract_mode="extend_task_class",
        acceptance_criteria=(),
    )
    return handed[-1], " | ".join(result.failure_reasons)


def test_given_facts_ground_the_claim_class_table_is_complete() -> None:
    declared = _delegation_task_class_authority().task_classes
    kinds = {
        name: entry.complexity_contract.output_kind == "prose"
        for name, entry in declared.items()
        if entry.complexity_contract is not None
    }
    assert set(kinds) == set(declared)
    assert sorted(n for n, prose in kinds.items() if prose) == sorted(PROSE_CLASSES)
    assert sorted(n for n, prose in kinds.items() if not prose) == sorted(OTHER_CLASSES)


@pytest.mark.parametrize("task_class", PROSE_CLASSES)
async def test_given_facts_ground_the_claim_in_every_prose_class(
    task_class: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = _TASK + f"{MERGED} Say so."
    _, refused = await _gate(
        task_class,
        task,
        tmp_path,
        monkeypatch,
        Case(task, CLAIM, "piped", NOT_STARTED),
    )
    _, accepted = await _gate(
        task_class, task, tmp_path, monkeypatch, Case(task, CLAIM, "piped", MERGED)
    )

    assert "UNGROUNDED" in refused, refused
    assert REFUSAL in refused, refused
    assert REFUSAL not in accepted, accepted


@pytest.mark.parametrize("task_class", OTHER_CLASSES)
async def test_given_facts_ground_the_claim_keeps_code_and_data_classes(
    task_class: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    today = resolve_task_class_dod_checks(task_class, prompt=_TASK)[1]

    handed, said = await _gate(
        task_class,
        _TASK,
        tmp_path,
        monkeypatch,
        Case(_TASK, CLAIM, "piped", NOT_STARTED),
    )

    assert handed == today
    assert REFUSAL not in said, said


@pytest.mark.parametrize("task", [_TASK, "Is OMN-111 merged?"])
@pytest.mark.parametrize("task_class", PROSE_CLASSES + OTHER_CLASSES)
async def test_given_facts_ground_the_claim_no_facts_keeps_today_checks(
    task_class: str, task: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handed, _ = await _gate(task_class, task, tmp_path, monkeypatch)

    assert handed == resolve_task_class_dod_checks(task_class, prompt=task)[1]


# (asked, declared, output kind, facts given) -> checks run. One row per requirement.
_C = "claims_grounded"
DECISIONS = (
    ("R1 no facts: asked as is", ("a",), ("a",), "prose", False, ("a",)),
    ("R1 no facts, class declares it", ("a",), ("a", _C), "prose", False, ("a",)),
    ("R2 asked already: not twice", (_C, "a"), (_C, "a"), "prose", True, (_C, "a")),
    (
        "R3 prose with facts: at the end",
        ("b", "a"),
        ("a",),
        "prose",
        True,
        ("b", "a", _C),
    ),
    ("R4 declared, not prose", ("a",), ("a", _C), "structured", True, ("a", _C)),
    ("R5 code is left alone", ("a",), ("a",), "code", True, ("a",)),
    ("R5 patch is left alone", ("a",), ("a",), "patch", True, ("a",)),
    ("R5 structured is left alone", ("a",), ("a",), "structured", True, ("a",)),
    ("R5 unknown kind is left alone", ("a",), ("a",), None, True, ("a",)),
)


@pytest.mark.parametrize(
    ("asked", "declared", "kind", "facts", "runs"),
    [row[1:] for row in DECISIONS],
    ids=[row[0] for row in DECISIONS],
)
def test_given_facts_ground_the_claim_decides_the_checks(
    asked: tuple[str, ...],
    declared: tuple[str, ...],
    kind: str | None,
    facts: bool,
    runs: tuple[str, ...],
) -> None:
    decided = task_context.claim_checks(
        asked, declared, kind, facts, check_name=_C, output_kinds=("prose",)
    )

    assert decided == runs


def test_given_facts_ground_the_claim_rule_is_the_contract() -> None:
    policy = resolve_claim_grounding_policy()

    assert policy.check_name == _C
    assert policy.given_facts_output_kinds == ("prose",)


@pytest.mark.parametrize("facts", [NOT_STARTED, None], ids=["given", "none"])
async def test_given_facts_ground_the_claim_and_the_model_is_told_the_rule(
    facts: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A whole document run: the model reads the claim rule only when facts came."""
    rule = resolve_quality_rule(_C)
    assert rule is not None
    case = (
        Case(_TASK, CLAIM, "none")
        if facts is None
        else Case(_TASK, CLAIM, "piped", facts)
    )
    model = _Recorded(f"### ANSWER\n{CLAIM}")

    await run(case, tmp_path, monkeypatch, "document", model)

    said = " ".join(model.sent)
    assert (" ".join(rule.model_directive.split()[:6]) in said) is (facts is not None)


# Words that name a change or a thing are not a state the answer asserts. Each
# case is judged by the claim check itself, the facts given beside the task.
_NOT_STARTED_REFUSED = (
    "OMN-111 is merged",
    "OMN-111 merged",
    "OMN-111: merged into dev",
    "OMN-111 was refused",
    "OMN-111 is blocked",
    "The OMN-111 merge is in dev",
    "OMN-111 has a block",
    "OMN-111 hit a refusal",
)
_WORDS_PASS = (
    (NOT_STARTED, "OMN-111: Add refusal alarm handling to the sweep"),
    (NOT_STARTED, "OMN-111: Merge origin/dev (0a1b2c3d4) into the branch"),
    (NOT_STARTED, "chore(OMN-111): merge origin/dev and add caller_owed block"),
    (NOT_STARTED, "- OMN-111: merge origin/dev into the pull request branch."),
    (NOT_STARTED, "- OMN-111: Add caller_owed block to the node contract."),
    ("- OMN-111 check: last pass 11:21Z.", "OMN-111 last passed at 11:21Z."),
)


def _refused(
    facts: str, answer: str, policy: ModelClaimGroundingPolicy | None = None
) -> bool:
    verdict = evaluate_claim_grounding(
        content=answer,
        grounding_source=facts,
        policy=policy or resolve_claim_grounding_policy(),
        state_claim_source=facts,
    )
    return bool(verdict.ungrounded)


@pytest.mark.parametrize("answer", _NOT_STARTED_REFUSED)
def test_given_facts_ground_the_claim_refuses_a_state_word(answer: str) -> None:
    assert _refused(NOT_STARTED, answer)


@pytest.mark.parametrize(("facts", "answer"), _WORDS_PASS)
def test_given_facts_ground_the_claim_reads_a_change_word(
    facts: str, answer: str
) -> None:
    assert not _refused(facts, answer)


# Near-right patterns: each would also accept a claim the facts do not give.
_TOO_WIDE = {
    "every merge word": r"(?<![a-z])(?P<verb>merge[a-z]*)",
    "every refusal word": r"(?<![a-z])(?P<verb>refus[a-z]*)",
    "every block word": r"(?<![a-z])(?P<verb>block[a-z]*)",
    "the merge noun anywhere": r"(?<![a-z])(?P<verb>merge)(?![a-z])",
    "the block noun anywhere": r"(?<![a-z])(?P<verb>block)(?![a-z])",
    "the refusal noun anywhere": r"(?<![a-z])(?P<verb>refusal)(?![a-z])",
    "the word after a ticket and colon": r"^[ \t]*OMN-\d+:[ \t]+(?P<verb>[a-z]+)",
    "the word after a ticket": r"^[ \t]*OMN-\d+[ \t]+(?P<verb>[a-z]+)",
    "the word after is or was": r"(?<![a-z])(?:is|was)[ \t]+(?P<verb>[a-z]+)",
    "a merge word before into": r"(?P<verb>merg[a-z]*)(?=[ \t]+into)",
}


def _also_blanking(pattern: str) -> ModelClaimGroundingPolicy:
    policy = resolve_claim_grounding_policy()
    return policy.model_copy(
        update={
            "imperative_subject_patterns": (
                *policy.imperative_subject_patterns,
                pattern,
            )
        }
    )


@pytest.mark.parametrize("name", _TOO_WIDE)
def test_given_facts_ground_the_claim_a_wider_pattern_loses_a_refusal(
    name: str,
) -> None:
    policy = _also_blanking(_TOO_WIDE[name])
    assert not all(
        _refused(NOT_STARTED, answer, policy) for answer in _NOT_STARTED_REFUSED
    )


def test_given_facts_ground_the_claim_the_refusals_need_the_state_words() -> None:
    policy = _also_blanking(r"(?<![a-z])(?P<verb>(?:merg|refus|block)[a-z]*)")
    assert not any(
        _refused(NOT_STARTED, answer, policy) for answer in _NOT_STARTED_REFUSED
    )
