# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the hand-over of an accepted draft's steps refuses, records and leaves alone (OMN-27838)."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.models.landing_bus_tick import (
    EnumBusTickFailureReason,
    EnumBusTickStateSource,
    EnumBusTickStatus,
    ModelLandingBusTickResult,
    ModelLandingTickStateRecord,
)
from omnimarket.models.landing_decision import ModelLandingFacts
from omnimarket.models.landing_tick_record import ModelLandingTickRecord
from omnimarket.nodes.node_landing_temporal_workflow import (
    runtime_landing_temporal,
)
from omnimarket.nodes.node_landing_temporal_workflow.models.model_landing_temporal import (
    ModelLandingPassStepInput,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect import (
    NodePrLandingBusTickEffect,
    runtime_bus_tick,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.handlers.handler_pr_landing_bus_tick import (
    HandlerPrLandingBusTick,
    _still_open,
    bus_tick_topics,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.handlers.handler_pr_landing_draft_steps import (
    HandlerPrLandingDraftSteps,
    ProtocolContractHeal,
    ProtocolLabProverStep,
    ProtocolLabStateReader,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.models.model_bus_tick_overlay import (
    ModelBusTickDraftStepsOverlay,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.models.model_draft_steps import (
    ModelDraftStepsRequest,
    ModelDraftStepsResult,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_draft_step import (
    EnumLandingDraftStep,
    ModelLandingDraftStep,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_facts import (
    ModelLandingPrFacts,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.handlers.handler_pr_landing_watcher_facts import (
    map_watcher_state,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.models.model_watcher_facts_overlay import (
    ModelWatcherFactsOverlay,
)
from tests.nodes.node_pr_landing_snapshot_effect.test_draft_steps_act_omn27838 import (
    NOW,
    PR,
    SHORT,
    WATCHER_OVERLAY_EXAMPLE,
    _draft_facts,
    _head,
    _Pass,
)

pytestmark = pytest.mark.unit

HEAD = "a" * 40
OTHER_HEAD = "c" * 40


def _step(
    step: EnumLandingDraftStep,
    *,
    number: int = 1,
    head: str = HEAD,
    conflict: bool = False,
) -> ModelLandingDraftStep:
    return ModelLandingDraftStep(
        pr=f"OmniNode-ai/omnimarket#{number}",
        head_sha=head,
        step=step,
        base_conflict=conflict,
    )


def _row(number: int, **over: Any) -> dict[str, Any]:
    row = {
        "pr": f"OmniNode-ai/omnimarket#{number}",
        "head_sha": HEAD,
        "head_ref": f"branch-{number}",
        "base_ref": "dev",
        "base_sha": "b" * 40,
        "state": "open",
        "ci": "green",
        "merge_state": "conflicting",
        "created_at": "2026-12-29T06:00:00Z",
    }
    row.update(over)
    return row


def _request(
    steps: tuple[ModelLandingDraftStep, ...], rows: list[dict[str, Any]]
) -> ModelDraftStepsRequest:
    facts = ModelLandingFacts.model_validate(
        {
            "tick": 5,
            "observed_at": NOW.isoformat(),
            "prs": rows,
            "state": {"last_tick": 4, "records": []},
        }
    )
    return ModelDraftStepsRequest(
        steps=steps,
        facts=facts,
        now=NOW,
        lab_repos=("omnimarket",),
        ledger_path="~/ledger.md",
    )


class _Nodes:
    """The heal node, the lab prover node and the lab state, each answering what the test says."""

    def __init__(
        self,
        *,
        heal: dict[str, str] | None = None,
        terminal: str | None = None,
        spawn: str = "spawned",
        members: list[list[str]] | None = None,
    ) -> None:
        self.heal_outcomes = heal or {}
        self.terminal = terminal
        self.spawn = spawn
        self.members = members or []
        self.calls: list[str] = []
        self.heal_requests: list[Any] = []
        self.prover_requests: list[Any] = []

    def handler(self) -> HandlerPrLandingDraftSteps:
        services = {
            ProtocolContractHeal: SimpleNamespace(handle=self._heal),
            ProtocolLabProverStep: SimpleNamespace(handle=self._prove),
            ProtocolLabStateReader: SimpleNamespace(load_state=dict),
        }
        container: Any = SimpleNamespace(get_service=services.__getitem__)
        return HandlerPrLandingDraftSteps(container)

    def _heal(self, request: Any) -> Any:
        self.calls.append("heal")
        self.heal_requests.append(request)
        return SimpleNamespace(
            terminal_failure_cause=self.terminal,
            outcomes=[
                SimpleNamespace(subject=subject, outcome=outcome)
                for subject, outcome in self.heal_outcomes.items()
            ],
        )

    def _prove(self, request: Any) -> Any:
        self.calls.append("prove")
        self.prover_requests.append(request)
        return SimpleNamespace(
            next_state={"leases": {"omnimarket": {"members": self.members}}},
            outcomes=[
                SimpleNamespace(
                    kind="lab_spawn", subject="omnimarket", outcome=self.spawn
                )
            ],
        )


def test_the_hand_over_heals_first_and_takes_only_the_tried_joins() -> None:
    outcomes = {
        "omnimarket#1": "healed",
        "omnimarket#2": "running",
        "omnimarket#3": "refused",
        "omnimarket#4": "error",
    }
    steps = tuple(
        _step(EnumLandingDraftStep.JOIN_BASE, number=n, conflict=True)
        for n in (1, 2, 3, 4)
    )
    nodes = _Nodes(heal=outcomes)
    result = nodes.handler().handle(_request(steps, [_row(n) for n in (1, 2, 3, 4)]))
    assert result.taken == steps[:3]
    assert result.pushes == 1
    assert nodes.calls == ["heal", "prove"]
    assert nodes.heal_requests[0].head_refs["omnimarket#1"] == "branch-1"
    assert nodes.heal_requests[0].bases["omnimarket#1"] == "dev"


@pytest.mark.parametrize(
    ("step", "rows"),
    [
        (_step(EnumLandingDraftStep.JOIN_BASE), [_row(1)]),
        (_step(EnumLandingDraftStep.WHOLE_TESTS, conflict=True), [_row(1)]),
        (_step(EnumLandingDraftStep.JOIN_BASE, conflict=True), [_row(2)]),
        (
            _step(EnumLandingDraftStep.JOIN_BASE, conflict=True),
            [_row(1, head_ref=None)],
        ),
        (
            _step(EnumLandingDraftStep.JOIN_BASE, conflict=True),
            [_row(1, base_ref=None, base_sha=None)],
        ),
    ],
    ids=["behind", "not-a-join", "no-row", "no-head-branch", "no-base-branch"],
)
def test_the_heal_node_is_not_called_for(
    step: ModelLandingDraftStep, rows: list[dict[str, Any]]
) -> None:
    nodes = _Nodes()
    result = nodes.handler().handle(_request((step,), rows))
    assert result == ModelDraftStepsResult()
    assert nodes.calls == ["prove"]


def test_a_heal_that_could_not_run_raises() -> None:
    nodes = _Nodes(terminal="no clone")
    step = _step(EnumLandingDraftStep.JOIN_BASE, conflict=True)
    with pytest.raises(RuntimeError, match="no clone"):
        nodes.handler().handle(_request((step,), [_row(1)]))


@pytest.mark.parametrize(
    ("spawn", "member", "taken"),
    [
        ("spawned", ["omnimarket#1", HEAD], True),
        ("failed", ["omnimarket#1", HEAD], False),
        ("spawned", ["omnimarket#1", OTHER_HEAD], False),
        ("spawned", ["omnimarket#2", HEAD], False),
    ],
    ids=["in-the-job", "not-spawned", "another-head", "not-in-the-job"],
)
def test_a_prover_step_is_taken_only_when_its_job_started(
    spawn: str, member: list[str], taken: bool
) -> None:
    step = _step(EnumLandingDraftStep.WHOLE_TESTS)
    nodes = _Nodes(spawn=spawn, members=[member])
    result = nodes.handler().handle(_request((step,), [_row(1)]))
    assert result.taken == ((step,) if taken else ())


def test_a_join_is_never_taken_by_the_prover(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    step = _step(EnumLandingDraftStep.JOIN_BASE)
    nodes = _Nodes(members=[["omnimarket#1", HEAD]])
    assert nodes.handler().handle(_request((step,), [_row(1)])).taken == ()
    assert nodes.prover_requests[0].ledger_path == str(tmp_path / "ledger.md")
    assert nodes.prover_requests[0].lab_repos == ["omnimarket"]


class _Hands:
    def __init__(self, *, raises: str = "", pushes: int = 0) -> None:
        self.raises = raises
        self.pushes = pushes
        self.requests: list[ModelDraftStepsRequest] = []

    def handle(self, request: ModelDraftStepsRequest) -> ModelDraftStepsResult:
        self.requests.append(request)
        if self.raises:
            raise RuntimeError(self.raises)
        return ModelDraftStepsResult(taken=request.steps, pushes=self.pushes)


def _tick(
    world: _Pass, facts: ModelLandingFacts, hands: _Hands | None
) -> tuple[ModelLandingBusTickResult, dict[str, Any]]:
    """One served tick of ``world`` with these hands, and the completed event it published."""
    world.now += timedelta(seconds=180)
    world.tick += 1
    facts = facts.model_copy(update={"tick": world.tick, "observed_at": world.now})
    record = ModelLandingTickRecord(
        correlation_id=uuid4(), tick=world.tick, facts=facts, provenance="test"
    )
    topics = bus_tick_topics()
    world.log.append(
        topics.facts, str(world.tick), record.model_dump_json().encode("utf-8")
    )
    handler = HandlerPrLandingBusTick(
        overlay=world.overlay,
        host="h1",
        log=world.log,
        clock=lambda: world.now,
        hands=hands,
    )
    result = handler.handle(handler.request("test"))
    assert result.status is EnumBusTickStatus.COMPLETED, result
    event = world.log.tail(topics.completed, 8).records[-1].value
    return result, json.loads(event)


def _planned(state: ModelLandingTickStateRecord) -> list[str]:
    return [r.draft_step.value for r in state.state.records if r.draft_step is not None]


def test_hands_that_raise_leave_the_tick_recorded_and_the_step_planned_again(
    tmp_path: Path,
) -> None:
    head = _head(tmp_path, accepted_by="lane=b")
    world = _Pass(tmp_path)
    facts = _draft_facts(tmp_path, head)

    result, event = _tick(world, facts, _Hands(raises="x" * 1000))
    assert result.draft_steps_failure.startswith("RuntimeError: xxx")
    assert len(result.draft_steps_failure) == 400
    assert event["draft_steps_failure"] == result.draft_steps_failure
    assert "draft_steps_taken" not in event
    assert result.draft_steps_taken == ()
    assert _planned(world.state()) == []

    hands = _Hands(pushes=2)
    result, event = _tick(world, facts, hands)
    taken = [f"{SHORT}@{head}:whole_tests"]
    assert list(result.draft_steps_taken) == taken
    assert event["draft_steps_taken"] == taken
    assert event["writes_performed"] == 2
    assert "draft_steps_failure" not in event
    assert _planned(world.state()) == ["whole_tests"]


def test_a_tick_with_nothing_taken_writes_no_draft_fields(tmp_path: Path) -> None:
    head = _head(tmp_path, accepted_by="lane=b")
    world = _Pass(tmp_path)
    world.overlay = world.overlay.model_copy(update={"draft_steps": None})
    hands = _Hands()
    result, event = _tick(world, _draft_facts(tmp_path, head), hands)
    # no section: hands that are there are not called
    assert hands.requests == []
    assert result.draft_steps_failure == ""
    assert not {"draft_steps_taken", "draft_steps_failure"} & set(event)
    stored = world.log.tail(bus_tick_topics().state, 8).records[-1].value
    assert "draft_taken" not in json.loads(stored)


def test_taken_steps_stay_until_the_head_moves_or_the_record_goes() -> None:
    def rows(*pairs: tuple[int, str]) -> Any:
        return [
            SimpleNamespace(pr=f"OmniNode-ai/omnimarket#{n}", head_sha=head)
            for n, head in pairs
        ]

    keys = (
        f"omnimarket#1@{HEAD}:whole_tests",
        f"omnimarket#2@{HEAD}:lab_line",
        f"omnimarket#3@{HEAD}:lab_line",
        f"omnimarket#4@{HEAD}:lab_line",
        f"omnimarket#1@{HEAD}:whole_tests",
    )
    facts: Any = SimpleNamespace(prs=rows((1, HEAD), (2, OTHER_HEAD)))
    state: Any = SimpleNamespace(records=rows((2, HEAD), (3, HEAD)))
    assert _still_open(keys, facts, state) == (keys[0], keys[2])


def test_the_pass_line_of_a_served_tick() -> None:
    correlation_id = uuid4()
    full = ModelLandingBusTickResult(
        correlation_id=correlation_id,
        scope="OmniNode-ai/omnimarket",
        host="h1",
        status=EnumBusTickStatus.COMPLETED,
        epoch=3,
        sequence=4,
        state_source=EnumBusTickStateSource.CARRIED,
        draft_steps_taken=("k",),
        draft_steps_failure="why",
    )
    assert HandlerPrLandingBusTick.tick_line(full) == {
        "correlation_id": str(correlation_id),
        "status": "completed",
        "epoch": 3,
        "sequence": 4,
        "state_source": "carried",
        "actions": 0,
        "draft_steps_taken": ["k"],
        "draft_steps_failure": "why",
    }
    failed = ModelLandingBusTickResult(
        correlation_id=correlation_id,
        scope="OmniNode-ai/omnimarket",
        host="h1",
        status=EnumBusTickStatus.FAILED,
        held_by_run="r",
        lease_reason="l",
        failure_reason=EnumBusTickFailureReason.FACTS_STALE,
        failure_detail="old",
    )
    assert HandlerPrLandingBusTick.tick_line(failed) == {
        "correlation_id": str(correlation_id),
        "status": "failed",
        "held_by_run": "r",
        "lease_reason": "l",
        "failure_reason": "facts_stale",
        "failure_detail": "old",
    }


def test_the_temporal_pass_names_the_reason_of_a_failure_without_detail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _Pass(tmp_path, hands=False)
    monkeypatch.setattr(
        runtime_bus_tick, "load_bus_tick_overlay", lambda: world.overlay
    )
    monkeypatch.setattr(runtime_bus_tick, "build_log", lambda _overlay: world.log)

    def failed(_self: Any, request: Any) -> ModelLandingBusTickResult:
        return ModelLandingBusTickResult(
            correlation_id=request.correlation_id,
            scope=request.scope,
            host="h1",
            status=EnumBusTickStatus.FAILED,
            failure_reason=EnumBusTickFailureReason.FACTS_STALE,
        )

    monkeypatch.setattr(NodePrLandingBusTickEffect, "handle", failed)
    decision = runtime_landing_temporal.serve_one_tick(
        ModelLandingPassStepInput(
            step="decide", step_key="k", workflow_id="w", run_id="r"
        ),
        {world.overlay.host_env: "h1"},
    )
    assert decision.detail == "facts_stale"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("repos_root", ""),
        ("lab_root", ""),
        ("ledger_path", ""),
        ("lab_repos", []),
        ("prover_argv", []),
        ("kill_wait_seconds", -1),
    ],
)
def test_the_overlay_section_refuses(field: str, value: Any, tmp_path: Path) -> None:
    good = _Pass(tmp_path).overlay.draft_steps
    assert good is not None
    with pytest.raises(ValidationError, match=field):
        ModelBusTickDraftStepsOverlay.model_validate(
            {**good.model_dump(), field: value}
        )


def test_the_hand_over_counts_no_negative_pushes() -> None:
    with pytest.raises(ValidationError, match="pushes"):
        ModelDraftStepsResult(pushes=-1)


def test_the_head_branch_of_the_facts_is_never_empty() -> None:
    row = _row(1, head_ref=None)
    assert "head_ref" not in ModelLandingPrFacts.model_validate(row).model_dump()
    with pytest.raises(ValidationError, match="head_ref"):
        ModelLandingPrFacts.model_validate({**row, "head_ref": ""})


def test_a_watcher_row_without_a_head_branch_carries_none() -> None:
    state = {
        "last_tick": "2026-12-29T07:00:00Z",
        "prs": {
            PR: {
                "facts": {
                    "repo": "omnimarket",
                    "number": 7001,
                    "state": "OPEN",
                    "head_sha": HEAD,
                    "base": "dev",
                    "draft": True,
                    "created_at": "2026-12-29T06:00:00Z",
                }
            }
        },
    }
    document = yaml.safe_load(WATCHER_OVERLAY_EXAMPLE.read_text(encoding="utf-8"))
    overlay = ModelWatcherFactsOverlay.model_validate(
        {**document, "owner": "OmniNode-ai", "repositories": ["omnimarket"]}
    )
    assert [p.head_ref for p in map_watcher_state(state, overlay).prs] == [None]


def test_the_host_ports_take_paths_under_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "lab").mkdir()
    (tmp_path / "lab" / "state.json").write_text('{"fails": {}}')
    roots: list[Path] = []
    build = runtime_bus_tick.heal_container

    async def recording(repos_root: Path) -> Any:
        roots.append(repos_root)
        return await build(repos_root)

    monkeypatch.setattr(runtime_bus_tick, "heal_container", recording)
    settings = ModelBusTickDraftStepsOverlay(
        repos_root="~/clones",
        lab_root="~/lab",
        lab_repos=("omnimarket",),
        prover_argv=("prover",),
        ledger_path="~/ledger.md",
        kill_wait_seconds=0,
    )
    box = asyncio.run(runtime_bus_tick._draft_box(settings))
    reader: Any = ProtocolLabStateReader
    assert box.get_service(reader).load_state() == {"fails": {}}
    assert roots == [tmp_path / "clones"]


def test_a_pass_with_the_section_and_no_hands_reports_no_failure(
    tmp_path: Path,
) -> None:
    head = _head(tmp_path, accepted_by="lane=b")
    world = _Pass(tmp_path)
    result, event = _tick(world, _draft_facts(tmp_path, head), None)
    assert result.draft_steps_failure == ""
    assert "draft_steps_failure" not in event
    assert _planned(world.state()) == []
