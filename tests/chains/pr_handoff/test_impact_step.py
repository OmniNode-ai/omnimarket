# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The impact step of the PR handoff workflow (OMN-21877, file-level slice).

On accept the orchestrator sends the code graph's ``reach`` and ``importers`` lookups for the
request's changed files; answers are kept on the request's row under their key; at ready a short
table is rendered from whatever arrived and carried on the handed-off terminal. Nothing waits for
an answer: every case here ends with the handoff's own terminal intact.

Fixture-pinned: the changed files, the answers and the exact rendered table are literals below.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError

from omnimarket.events.topics import (
    CODE_GRAPH_LOOKUP_ANSWERED_TOPIC_V1,
    CODE_GRAPH_LOOKUP_REQUESTED_TOPIC_V1,
)
from omnimarket.models.model_code_graph_lookup import (
    EnumCodeGraphQuestion,
    ModelCodeGraphLookupCommand,
)
from omnimarket.models.pr_handoff import (
    ModelPrHandoffAccepted,
    ModelPrHandoffHandedOff,
    ModelPrHandoffLandingScopeReading,
)
from omnimarket.models.work_ledger_append import EnumWorkLedgerAppendStatus
from omnimarket.nodes.node_pr_handoff_orchestrator.event_topics import publish_topic_for
from omnimarket.nodes.node_pr_handoff_orchestrator.models.model_pr_handoff_impact_answer_ingress import (
    ModelPrHandoffImpactAnswerIngress,
)
from tests.chains.pr_handoff import _builders as b

pytestmark = pytest.mark.unit

ACCEPTED = EnumWorkLedgerAppendStatus.ACCEPTED
FILES = (
    "src/omnimarket/models/pr_handoff/model_pr_handoff_requested.py",
    "src/omnimarket/nodes/node_pr_handoff_orchestrator/orchestration/core.py",
)
GRAPH_COMMIT = "0f70a95aed1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e"

IMPORTERS_ANSWERS: dict[str, list[str]] = {
    FILES[0]: [
        "src/omnimarket/models/pr_handoff/__init__.py",
        "src/omnimarket/nodes/node_pr_handoff_decision_compute/handlers/handler_pr_handoff_decision.py",
    ],
    FILES[1]: [
        "src/omnimarket/nodes/node_pr_handoff_orchestrator/handlers/handler_pr_handoff_orchestrator.py",
    ],
}
REACH_MATCHES = [
    "src/omnimarket/models/pr_handoff/__init__.py",
    "src/omnimarket/nodes/node_pr_handoff_orchestrator/handlers/handler_pr_handoff_orchestrator.py",
    "tests/chains/pr_handoff/_builders.py",
    "tests/unit/nodes/node_pr_handoff_orchestrator/test_landing_scope_composition.py",
]

EXPECTED_TABLE = f"""Impact of omnimarket#4242 at head {b.HEAD[:7]} (code graph omnimarket@{GRAPH_COMMIT[:7]})
| changed file | dependents (importers) |
|---|---|
| {FILES[0]} | 2: src/omnimarket/models/pr_handoff/__init__.py, src/omnimarket/nodes/node_pr_handoff_decision_compute/handlers/handler_pr_handoff_decision.py |
| {FILES[1]} | 1: src/omnimarket/nodes/node_pr_handoff_orchestrator/handlers/handler_pr_handoff_orchestrator.py |
reached files (transitive, non-test): 2: src/omnimarket/models/pr_handoff/__init__.py, src/omnimarket/nodes/node_pr_handoff_orchestrator/handlers/handler_pr_handoff_orchestrator.py
reaching tests: 2: tests/chains/pr_handoff/_builders.py, tests/unit/nodes/node_pr_handoff_orchestrator/test_landing_scope_composition.py"""


def _request(cid: UUID, **overrides: Any) -> Any:
    return b.request(cid, changed_files=FILES, **overrides)


def _lookups(run: b.HandoffRun) -> list[ModelCodeGraphLookupCommand]:
    return [
        e.payload
        for e in run.events
        if isinstance(e.payload, ModelCodeGraphLookupCommand)
    ]


def _answer(
    command: ModelCodeGraphLookupCommand, **overrides: Any
) -> ModelPrHandoffImpactAnswerIngress:
    """The code graph's answered event for ``command``, from the pinned fixture."""
    if command.question is EnumCodeGraphQuestion.REACH:
        paths = REACH_MATCHES
    else:
        paths = IMPORTERS_ANSWERS[command.path or ""]
    data: dict[str, Any] = {
        "correlation_id": command.correlation_id,
        "question": command.question.value,
        "repo": b.REPO,
        "status": "found",
        "answered_from": GRAPH_COMMIT,
        "matches": [{"path": p} for p in paths],
    }
    data.update(overrides)
    return ModelPrHandoffImpactAnswerIngress.model_validate(data)


async def _row_json(run: b.HandoffRun) -> str:
    row, _ = await run.store.load(b.KEY)
    assert row is not None
    return row.model_dump_json()


async def _accepted(cid: UUID, **kw: Any) -> b.HandoffRun:
    run = await b.drive([ACCEPTED], [(_request(cid, **kw), cid)])
    return run


def _handed_off(run: b.HandoffRun) -> ModelPrHandoffHandedOff:
    done = [
        e.payload for e in run.events if isinstance(e.payload, ModelPrHandoffHandedOff)
    ]
    assert len(done) == 1
    return done[0]


async def test_accept_sends_reach_and_one_importers_lookup_per_file() -> None:
    cid = b.new_cid()
    run = await _accepted(cid)
    commands = _lookups(run)
    assert [c.question for c in commands] == [
        EnumCodeGraphQuestion.REACH,
        EnumCodeGraphQuestion.IMPORTERS,
        EnumCodeGraphQuestion.IMPORTERS,
    ]
    assert commands[0].paths == FILES
    assert [c.path for c in commands[1:]] == list(FILES)
    assert {c.repo for c in commands} == {b.REPO}
    # keyed by handoff and request, unique per question and input
    assert len({c.correlation_id for c in commands}) == 3
    assert all(str(cid) in c.correlation_id for c in commands)
    assert publish_topic_for(commands[0]) == CODE_GRAPH_LOOKUP_REQUESTED_TOPIC_V1
    accepted = [e for e in run.events if isinstance(e.payload, ModelPrHandoffAccepted)]
    assert len(accepted) == 1


async def test_answers_are_kept_and_the_table_is_rendered_at_ready() -> None:
    cid = b.new_cid()
    run = await _accepted(cid)
    for command in _lookups(run):
        await run.send(_answer(command), cid=cid)
    await run.send(b.observation(b.at(120)), cid=cid)
    handed = _handed_off(run)
    assert handed.impact_table == EXPECTED_TABLE


async def test_no_answers_still_hands_off_with_every_row_unread() -> None:
    cid = b.new_cid()
    run = await _accepted(cid)
    await run.send(b.observation(b.at(120)), cid=cid)
    handed = _handed_off(run)
    table = handed.impact_table or ""
    assert f"| {FILES[0]} | UNREAD (no answer yet) |" in table
    assert f"| {FILES[1]} | UNREAD (no answer yet) |" in table
    assert "reaching tests: UNREAD (no answer yet)" in table


async def test_not_found_and_failed_answers_render_unread_with_the_reason() -> None:
    cid = b.new_cid()
    run = await _accepted(cid)
    reach, imp0, imp1 = _lookups(run)
    await run.send(
        _answer(
            reach,
            status="not-found",
            matches=[],
            reason="no version is stored for omnimarket",
            answered_from=None,
        ),
        cid=cid,
    )
    await run.send(
        _answer(imp0, status="failed", matches=[], reason="memgraph timed out"), cid=cid
    )
    await run.send(
        _answer(imp1, status="not-found", matches=[], answered_from=None), cid=cid
    )
    await run.send(b.observation(b.at(120)), cid=cid)
    table = _handed_off(run).impact_table or ""
    assert (
        "reaching tests: UNREAD (not-found: no version is stored for omnimarket)"
        in table
    )
    assert f"| {FILES[0]} | UNREAD (failed: memgraph timed out) |" in table
    assert f"| {FILES[1]} | UNREAD (not-found) |" in table


async def test_a_duplicate_answer_is_dropped_and_the_first_stands() -> None:
    cid = b.new_cid()
    run = await _accepted(cid)
    commands = _lookups(run)
    for command in commands:
        await run.send(_answer(command), cid=cid)
    await run.send(_answer(commands[1], matches=[{"path": "src/other.py"}]), cid=cid)
    await run.send(b.observation(b.at(120)), cid=cid)
    assert _handed_off(run).impact_table == EXPECTED_TABLE


async def test_an_answer_after_the_terminal_is_dropped() -> None:
    cid = b.new_cid()
    run = await _accepted(cid)
    commands = _lookups(run)
    await run.send(b.observation(b.at(120)), cid=cid)
    before = await _row_json(run)
    emitted = await run.orchestrator.handle(_answer(commands[0]))
    after = await _row_json(run)
    assert emitted == []
    assert after == before
    assert (_handed_off(run).impact_table or "").count("UNREAD") >= 3


async def test_an_answer_for_a_superseded_request_is_dropped() -> None:
    old, new = b.new_cid(), b.new_cid()
    run = await b.drive(
        [ACCEPTED],
        [(_request(old), old), (_request(new, requested_at=b.at(30)), new)],
    )
    old_commands = [c for c in _lookups(run) if str(old) in c.correlation_id]
    new_commands = [c for c in _lookups(run) if str(new) in c.correlation_id]
    assert len(old_commands) == 3
    assert len(new_commands) == 3
    for command in old_commands:
        assert await run.orchestrator.handle(_answer(command)) == []
    await run.send(b.observation(b.at(120)), cid=new)
    assert (_handed_off(run).impact_table or "").count("UNREAD (no answer yet)") == 4


async def test_an_unasked_key_is_dropped() -> None:
    cid = b.new_cid()
    run = await _accepted(cid)
    stray = _lookups(run)[1].model_copy(
        update={"correlation_id": _lookups(run)[1].correlation_id[:-4] + "ffff"}
    )
    assert await run.orchestrator.handle(_answer(stray)) == []


async def test_no_lookups_without_changed_files_or_outside_the_landing_scope() -> None:
    cid = b.new_cid()
    run = await b.drive([ACCEPTED], [(b.request(cid), cid)])
    assert _lookups(run) == []
    await run.send(b.observation(b.at(120)), cid=cid)
    assert _handed_off(run).impact_table is None

    other = b.new_cid()
    scoped = await b.drive(
        [],
        [(_request(other), other)],
        landing_scope=ModelPrHandoffLandingScopeReading(repos=("omnibase_infra",)),
    )
    assert _lookups(scoped) == []


def test_the_ingress_refuses_a_lookup_answer_nobody_here_asked_for() -> None:
    with pytest.raises(ValidationError):
        ModelPrHandoffImpactAnswerIngress.model_validate(
            {
                "correlation_id": "code-graph-lookup-2026-12-07",
                "question": "reach",
                "repo": "omnimarket",
                "status": "found",
            }
        )


def test_the_answered_topic_is_the_code_graphs_own() -> None:
    assert (
        CODE_GRAPH_LOOKUP_ANSWERED_TOPIC_V1
        == "onex.evt.omnimarket.code-graph-lookup-answered.v1"
    )


async def test_a_clean_negative_answer_reads_zero_dependents_not_unread() -> None:
    cid = b.new_cid()
    run = await _accepted(cid)
    reach, imp0, _imp1 = _lookups(run)
    await run.send(_answer(reach, status="not-found", matches=[]), cid=cid)
    await run.send(_answer(imp0, status="not-found", matches=[]), cid=cid)
    await run.send(b.observation(b.at(120)), cid=cid)
    table = _handed_off(run).impact_table or ""
    assert f"| {FILES[0]} | 0 |" in table
    assert "reaching tests: 0" in table
    assert f"| {FILES[1]} | UNREAD (no answer yet) |" in table
