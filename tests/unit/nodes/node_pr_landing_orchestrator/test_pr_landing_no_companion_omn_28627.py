# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing workflow asks for no change-control companion (OMN-28627).

Three behaviours, each on the handler as the runtime builds it:

* ``no_companion_is_asked_for``: a green pull request of a repository the old
  settings did not exempt goes from its evaluation to its checks and reaches the
  arm request, with no companion command.
* ``old_companion_state_is_held_by_name``: a row stored in a companion wait by the old
  code writes nothing, and leaves only by a new head, a close or a merge.
* ``without_companion_every_other_stop_holds``: each other stop refuses alone.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import pytest
from pydantic import BaseModel

from omnimarket.events.pr_arm_gate import EnumArmActionMode, ModelArmGatePolicy
from omnimarket.events.pr_landing_companion import ModelPrLandingCompanionOutcome
from omnimarket.nodes.node_pr_arm_gate_compute.handlers.handler_arm_gate import (
    HandlerPrArmGate,
)
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    EnumPrLandingGithubFailureReason,
    EnumPrLandingGithubMode,
    EnumPrLandingGithubOperation,
    ModelGithubCheckRunFact,
    ModelGithubPrStateFact,
    ModelPrLandingGithubRequest,
)
from omnimarket.nodes.node_pr_landing_orchestrator.handlers import (
    HandlerPrLandingOrchestrator,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models import (
    EnumPrLandingAgentReason,
    EnumPrLandingState,
    ModelPrLandingAgentNeeded,
    ModelPrLandingTransitioned,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.enum_pr_landing_companion_status import (
    EnumPrLandingCompanionStatus,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_gate_facts import (
    EnumPrLandingFactState,
    ModelPrLandingGateFacts,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_ingress import (
    ModelPrLandingCompanionOutcomeIngress,
    ModelPrLandingGithubFailedIngress,
    ModelPrLandingReconcileCommand,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_workflow_row import (
    ModelPrLandingWorkflowRow,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.contract_config import (
    load_contract_config,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.core import (
    PrLandingOrchestratorConfig,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.outbox import (
    companion_command_id,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.row_store import (
    InMemoryPrLandingRowStore,
    encode_row,
)
from omnimarket.nodes.node_pr_landing_reducer.handlers.handler_pr_landing_reducer import (
    HandlerPrLandingReducer,
)
from omnimarket.nodes.node_pr_lifecycle_fix_effect.models.model_fix_command import (
    ModelPrLifecycleFixCommand,
)
from tests.unit.nodes.node_pr_landing_orchestrator._builders import (
    HEAD_1,
    HEAD_2,
    NODE_ID,
    PR,
    QUOTA,
    T0,
    FixedGateFacts,
    admit_goal,
    answer,
    later,
    only_request,
    passing_gate_facts,
    prompt,
    requests_in,
)

pytestmark = pytest.mark.unit

# Not named by the old exemption list; no lab proof duty.
OTHER = "OmniNode-ai/omniclaude"
# Named by the old exemption list, and a lab-proof repository.
EXEMPT = "OmniNode-ai/omnimarket"
_REPOS = (EXEMPT, OTHER)
_OLD_STATES = (
    EnumPrLandingState.COMPANION_PENDING,
    EnumPrLandingState.COMPANION_OPEN,
)
_OLD_PHRASE = "old companion state, not supported any more"
_COMMAND_ID = "old-derive-1"
_OLD_MARK = 'W/"old"'
_TITLE = "feat(OMN-28627): no companion"
_CHECK = "ci / test"


def _config(**changes: Any) -> PrLandingOrchestratorConfig:
    """The contract's own block; only the arm policy and the modes are overridden."""
    base = load_contract_config()
    changes.setdefault(
        "arm_policy",
        ModelArmGatePolicy(action_mode=EnumArmActionMode.ENFORCE, kill_switch=False),
    )
    return replace(base, **changes)


def _enforcing(**changes: Any) -> PrLandingOrchestratorConfig:
    modes = dict.fromkeys(_REPOS, EnumPrLandingGithubMode.ENFORCE)
    return _config(github_mode_by_repository=modes, **changes)


def _handler(
    config: PrLandingOrchestratorConfig,
    *,
    store: InMemoryPrLandingRowStore | None = None,
    facts: FixedGateFacts | None = None,
) -> tuple[HandlerPrLandingOrchestrator, InMemoryPrLandingRowStore]:
    store = store if store is not None else InMemoryPrLandingRowStore()
    handler = HandlerPrLandingOrchestrator(
        reducer=HandlerPrLandingReducer(),
        arm_gate=HandlerPrArmGate(),
        config=config,
        store=store,
        gate_facts=facts if facts is not None else passing_gate_facts(),
    )
    return handler, store


def _fact(
    *,
    head: str = HEAD_1,
    state: str = "open",
    merged: bool = False,
    draft: bool = False,
    title: str = _TITLE,
    labels: tuple[str, ...] = (),
) -> ModelGithubPrStateFact:
    return ModelGithubPrStateFact.model_validate(
        {
            "pr_number": PR,
            "head_sha": head,
            "base_ref": "dev",
            "state": state,
            "merged": merged,
            "draft": draft,
            "title": title,
            "labels": labels,
            "auto_merge_armed": False,
            "pr_node_id": NODE_ID,
            "mergeable_state": "clean",
        }
    )


def _run(
    head: str = HEAD_1,
    *,
    status: str = "completed",
    conclusion: str | None = "success",
) -> ModelGithubCheckRunFact:
    return ModelGithubCheckRunFact(
        check_run_id=9001,
        name=_CHECK,
        status=status,
        conclusion=conclusion,
        head_sha=head,
        details_url="https://github.com/o/r/actions/runs/1/job/9001",
        app_slug="github-actions",
        check_suite_id=None,
    )


def _commands(emitted: list[BaseModel]) -> list[ModelPrLifecycleFixCommand]:
    return [e for e in emitted if isinstance(e, ModelPrLifecycleFixCommand)]


def _states(emitted: list[BaseModel]) -> list[EnumPrLandingState]:
    return [e.to_state for e in emitted if isinstance(e, ModelPrLandingTransitioned)]


def _writes(emitted: list[BaseModel]) -> list[BaseModel]:
    """Everything that could change the code host or ask for work."""
    reads = (
        EnumPrLandingGithubOperation.READ_PR_STATE,
        EnumPrLandingGithubOperation.READ_HEAD_CHECKS,
    )
    return [
        *_commands(emitted),
        *(r for r in requests_in(emitted) if r.operation not in reads),
        *(e for e in emitted if isinstance(e, ModelPrLandingAgentNeeded)),
    ]


async def _to_head_read(
    handler: HandlerPrLandingOrchestrator,
    repo: str,
    *,
    fact: ModelGithubPrStateFact | None = None,
    goal: bool = True,
) -> tuple[list[BaseModel], ModelPrLandingGithubRequest | None]:
    read = only_request(await handler.handle(prompt(repo=repo)))
    if goal:
        await admit_goal(handler, repo, PR, HEAD_1)
    emitted = await handler.handle(answer(read, pr_state=fact or _fact()))
    sent = requests_in(emitted)
    return emitted, sent[0] if sent else None


async def _to_arm(
    handler: HandlerPrLandingOrchestrator, repo: str, **kwargs: Any
) -> list[BaseModel]:
    """Prompt, read, head checks green; return everything the two answers emitted."""
    emitted, head_read = await _to_head_read(handler, repo, **kwargs)
    assert head_read is not None, _states(emitted)
    assert head_read.operation is EnumPrLandingGithubOperation.READ_HEAD_CHECKS
    return emitted + await handler.handle(answer(head_read, check_runs=(_run(),)))


def _arms(emitted: list[BaseModel]) -> list[ModelPrLandingGithubRequest]:
    ops = (
        EnumPrLandingGithubOperation.ARM_AUTO_MERGE,
        EnumPrLandingGithubOperation.ENQUEUE,
    )
    return [r for r in requests_in(emitted) if r.operation in ops]


# ------------------------------------------------------------------- AC1


async def test_no_companion_is_asked_for_and_the_product_arm_goes_out() -> None:
    """The positive case: a repository the old list did not exempt, dry run."""
    handler, store = _handler(_config())
    emitted = await _to_arm(handler, OTHER)

    assert _commands(emitted) == []
    assert EnumPrLandingState.COMPANION_PENDING not in _states(emitted)
    (arm,) = _arms(emitted)
    assert arm.operation is EnumPrLandingGithubOperation.ARM_AUTO_MERGE
    assert arm.mode is EnumPrLandingGithubMode.DRY_RUN
    assert arm.head_sha == HEAD_1
    row, _ = await store.load(f"{OTHER}#{PR}")
    assert row is not None
    assert row.landing is not None
    assert row.landing.companion.status is EnumPrLandingCompanionStatus.NONE


def test_no_companion_is_asked_for_and_the_settings_list_no_exemption() -> None:
    config = load_contract_config()
    assert not hasattr(config, "companion_exempt_repos")
    assert not hasattr(config, "companion_required")


# ------------------------------------------------------------------- held rows


def _old_row(
    state: EnumPrLandingState, repo: str = OTHER, **changes: Any
) -> ModelPrLandingWorkflowRow:
    """A row as the old code stored it while it waited for a companion."""
    companion: dict[str, Any] = (
        {"status": "pending", "command_id": _COMMAND_ID}
        if state is EnumPrLandingState.COMPANION_PENDING
        else {"status": "open", "occ_pr": 77}
    )
    key = f"{repo}#{PR}"
    fields: dict[str, Any] = {
        "repository": repo,
        "pr_number": PR,
        "landing_key": key,
        "updated_at": T0,
        "reads_issued": 1,
        "reads_answered": 1,
        "pr_state_etag": _OLD_MARK,
        "observed_ticket_ids": ("OMN-28627",),
        "base_ref": "dev",
        "merge_state_status": "clean",
        "pr_node_id": NODE_ID,
        "landing": {
            "repository": repo,
            "pr_number": PR,
            "landing_key": key,
            "head_sha": HEAD_1,
            "state": state,
            "seq": 3,
            "source_seq": 9,
            "state_entry_generation": 2,
            "entered_state_at": T0,
            "ticket_ids": ("OMN-28627",),
            "companion": companion,
        },
    }
    fields.update(changes)
    return ModelPrLandingWorkflowRow.model_validate(fields)


def _seed(row: ModelPrLandingWorkflowRow) -> InMemoryPrLandingRowStore:
    store = InMemoryPrLandingRowStore()
    store._rows[row.landing_key] = (encode_row(row), 1)
    return store


def _raw(store: InMemoryPrLandingRowStore, repo: str = OTHER) -> str:
    return store._rows[f"{repo}#{PR}"][0]


async def _load(
    store: InMemoryPrLandingRowStore, repo: str = OTHER
) -> ModelPrLandingWorkflowRow:
    row, _ = await store.load(f"{repo}#{PR}")
    assert row is not None
    assert row.landing is not None
    return row


def _tick(at: datetime, repo: str = OTHER) -> Any:
    return ModelPrLandingReconcileCommand.model_validate(
        {"repository": repo, "pr_number": PR, "requested_at": at, "tick_id": "tick-1"}
    )


class _Server:
    """Answers 304 to the mark it last handed out, else the full fact."""

    def __init__(self, fact: ModelGithubPrStateFact, mark: str = _OLD_MARK) -> None:
        self.fact = fact
        self.mark = mark

    def reply(self, request: ModelPrLandingGithubRequest) -> Any:
        if request.etag == self.mark:
            return answer(request, not_modified=True, etag=self.mark)
        return answer(request, pr_state=self.fact, etag=self.mark)


def _failed(
    request: ModelPrLandingGithubRequest,
) -> ModelPrLandingGithubFailedIngress:
    return ModelPrLandingGithubFailedIngress(
        correlation_id=request.correlation_id,
        operation=request.operation,
        mode=request.mode,
        repository=request.repository,
        pr_number=request.pr_number,
        head_sha=request.head_sha,
        http_status=500,
        quota=QUOTA,
        reason=EnumPrLandingGithubFailureReason.SERVER_ERROR,
        detail="server error",
    )


_WAYS_OUT: dict[str, tuple[dict[str, Any], EnumPrLandingState]] = {
    "new head": ({"head": HEAD_2}, EnumPrLandingState.CHECKS_PENDING),
    "closed": ({"state": "closed"}, EnumPrLandingState.CLOSED),
    "merged": ({"state": "closed", "merged": True}, EnumPrLandingState.MERGED),
}


@pytest.mark.parametrize("state", _OLD_STATES)
@pytest.mark.parametrize("kind", ["MINTED", "DECLINED", "ERROR"])
async def test_old_companion_state_is_held_by_name_against_a_late_outcome(
    state: EnumPrLandingState, kind: str
) -> None:
    store = _seed(_old_row(state))
    handler, _ = _handler(_enforcing(), store=store)
    before = _raw(store)
    extra: dict[str, Any] = (
        {"occ_pr": 77, "stamped": True, "armed": True}
        if kind == "MINTED"
        else {"decline_code": "UNCLASSIFIED", "decline_reason": "no"}
        if kind == "DECLINED"
        else {"error_reason": "no"}
    )
    outcome = ModelPrLandingCompanionOutcomeIngress.model_validate(
        ModelPrLandingCompanionOutcome(
            kind=kind,
            op="derive",
            repository=OTHER,
            pr_number=PR,
            head_sha=HEAD_1,
            correlation_id=companion_command_id(f"{OTHER}#{PR}", _COMMAND_ID),
            **extra,
        ).model_dump()
    )
    assert await handler.handle(outcome) == []
    assert _raw(store) == before


@pytest.mark.parametrize("state", _OLD_STATES)
async def test_old_companion_state_is_held_by_name_past_its_bound_and_a_restart(
    state: EnumPrLandingState,
) -> None:
    store = _seed(_old_row(state))
    handler, _ = _handler(_enforcing(), store=store)
    emitted = await handler.handle(_tick(later(600)))
    assert _writes(emitted) == []
    read = only_request(emitted)
    assert read.operation is EnumPrLandingGithubOperation.READ_PR_STATE
    row = await _load(store)
    assert row.landing is not None
    assert row.landing.state is state

    restarted, _ = _handler(_enforcing(), store=store)
    emitted = await restarted.handle(answer(read, pr_state=_fact()))
    assert _writes(emitted) == []
    emitted = await restarted.handle(_tick(later(2000)))
    assert _writes(emitted) == []
    row = await _load(store)
    assert row.landing is not None
    assert row.landing.state is state
    assert row.landing.armed is None
    assert row.agent_needed_sent == ()


@pytest.mark.parametrize("state", _OLD_STATES)
@pytest.mark.parametrize("change", [{"labels": ("do-not-merge",)}, {"draft": True}])
async def test_old_companion_state_is_held_by_name_against_a_new_hold_or_draft(
    state: EnumPrLandingState, change: dict[str, Any]
) -> None:
    store = _seed(_old_row(state))
    handler, _ = _handler(_enforcing(), store=store)
    read = only_request(await handler.handle(_tick(later(1))))
    emitted = await handler.handle(answer(read, pr_state=_fact(**change)))
    assert _writes(emitted) == []
    assert _states(emitted) == []
    row = await _load(store)
    assert row.landing is not None
    assert row.landing.state is state


@pytest.mark.parametrize("state", _OLD_STATES)
async def test_old_companion_state_is_held_by_name_until_a_new_head_which_goes_to_checks(
    state: EnumPrLandingState,
) -> None:
    """The companion record is still on the row; the evaluation does not read it."""
    store = _seed(_old_row(state))
    handler, _ = _handler(_enforcing(), store=store)
    read = only_request(await handler.handle(_tick(later(1))))
    original = await _load(store)
    assert original.landing is not None
    assert original.landing.companion.status in (
        EnumPrLandingCompanionStatus.PENDING,
        EnumPrLandingCompanionStatus.OPEN,
    )
    emitted = await handler.handle(answer(read, pr_state=_fact(head=HEAD_2)))
    assert _states(emitted) == [
        EnumPrLandingState.OBSERVED,
        EnumPrLandingState.CHECKS_PENDING,
    ]
    assert _commands(emitted) == []
    head_read = only_request(emitted)
    assert head_read.operation is EnumPrLandingGithubOperation.READ_HEAD_CHECKS
    assert head_read.head_sha == HEAD_2


@pytest.mark.parametrize("state", _OLD_STATES)
@pytest.mark.parametrize("way_out", list(_WAYS_OUT))
@pytest.mark.parametrize("late", ["success", "failure"])
async def test_old_companion_state_is_held_by_name_but_a_late_answer_frees_the_slot(
    state: EnumPrLandingState, way_out: str, late: str
) -> None:
    change, expected = _WAYS_OUT[way_out]
    store = _seed(_old_row(state))
    handler, _ = _handler(_enforcing(), store=store)
    first = only_request(await handler.handle(_tick(later(1))))

    restarted, _ = _handler(_enforcing(), store=store)
    late_answer = (
        answer(first, pr_state=_fact()) if late == "success" else _failed(first)
    )
    assert _writes(await restarted.handle(late_answer)) == []
    assert (await _load(store)).effect_in_flight is None

    read = only_request(await restarted.handle(_tick(later(2))))
    emitted = await restarted.handle(answer(read, pr_state=_fact(**change)))
    assert _writes(emitted) == []
    assert _states(emitted)[-1] is expected


@pytest.mark.parametrize("state", _OLD_STATES)
@pytest.mark.parametrize("way_out", list(_WAYS_OUT))
async def test_old_companion_state_is_held_by_name_and_a_discarded_read_leaves_no_mark(
    state: EnumPrLandingState, way_out: str
) -> None:
    """A read already answered is discarded; its ETag must not hide the way out."""
    change, expected = _WAYS_OUT[way_out]
    server = _Server(_fact(**change))
    row = _old_row(state, reads_issued=2, reads_answered=2)
    store = _seed(row)
    handler, _ = _handler(_enforcing(), store=store)
    first = only_request(await handler.handle(_tick(later(1))))
    # The stored row's read counter says this answer's read is already applied.
    stale = await _load(store)
    assert stale.effect_in_flight is not None
    assert first.etag == _OLD_MARK
    store = _seed(stale.model_copy(update={"reads_answered": stale.reads_issued}))
    handler, _ = _handler(_enforcing(), store=store)
    emitted = await handler.handle(
        answer(first, pr_state=server.fact, etag=server.mark)
    )
    assert _states(emitted) == []
    reloaded = await _load(store)
    assert reloaded.pr_state_etag is None
    assert reloaded.landing is not None
    assert reloaded.landing.state is state

    restarted, _ = _handler(_enforcing(), store=store)
    second = only_request(await restarted.handle(_tick(later(2))))
    assert second.etag is None
    emitted = await restarted.handle(server.reply(second))
    assert _states(emitted)[-1] is expected


@pytest.mark.parametrize("state", _OLD_STATES)
async def test_old_companion_state_is_held_by_name_on_a_304_and_the_next_read_is_full(
    state: EnumPrLandingState,
) -> None:
    server = _Server(_fact(head=HEAD_2))
    store = _seed(_old_row(state))
    handler, _ = _handler(_enforcing(), store=store)
    first = only_request(await handler.handle(_tick(later(1))))
    await handler.handle(server.reply(first))
    assert (await _load(store)).pr_state_etag is None
    second = only_request(await handler.handle(_tick(later(2))))
    emitted = await handler.handle(server.reply(second))
    assert _states(emitted)[-1] is EnumPrLandingState.CHECKS_PENDING


@pytest.mark.parametrize("state", _OLD_STATES)
async def test_old_companion_state_is_held_by_name_and_sends_no_stored_write(
    state: EnumPrLandingState,
) -> None:
    """An arm or a companion command left in a stored outbox is never sent."""
    row = _old_row(state)
    assert row.landing is not None
    intents = [
        {
            "kind": "github.arm",
            "repository": OTHER,
            "pr_number": PR,
            "head_sha": HEAD_1,
        },
        {
            "kind": "companion.verify",
            "repository": OTHER,
            "pr_number": PR,
            "head_sha": HEAD_1,
        },
    ]
    landing = row.landing.model_dump(mode="json") | {"outbox": intents}
    store = _seed(_old_row(state, landing=landing))
    handler, _ = _handler(_enforcing(), store=store)
    read = only_request(await handler.handle(_tick(later(1))))
    emitted = await handler.handle(answer(read, pr_state=_fact()))
    emitted += await handler.handle(_tick(later(2)))
    assert _writes(emitted) == []


async def test_a_row_in_observed_goes_on_as_usual() -> None:
    """The control beside the held rows."""
    row = _old_row(EnumPrLandingState.COMPANION_PENDING)
    assert row.landing is not None
    landing = row.landing.model_dump(mode="json") | {
        "state": "OBSERVED",
        "companion": {"status": "none"},
    }
    store = _seed(_old_row(EnumPrLandingState.COMPANION_PENDING, landing=landing))
    handler, _ = _handler(_enforcing(), store=store)
    read = only_request(await handler.handle(_tick(later(1))))
    emitted = await handler.handle(answer(read, pr_state=_fact(head=HEAD_2)))
    assert _states(emitted)[-1] is EnumPrLandingState.CHECKS_PENDING


@pytest.mark.parametrize("parked_by", ["draft", "expired", "none"])
async def test_no_companion_is_asked_for_by_a_late_outcome_in_another_state(
    parked_by: str,
) -> None:
    """A parked, escalated or checking row stays byte for byte."""
    store = InMemoryPrLandingRowStore()
    handler, _ = _handler(_enforcing(), store=store)
    fact = _fact(draft=parked_by == "draft")
    await _to_head_read(handler, OTHER, fact=fact)
    if parked_by == "expired":
        await handler.handle(_tick(later(600)))
    restarted, _ = _handler(_enforcing(), store=store)
    before = _raw(store)
    outcome = ModelPrLandingCompanionOutcomeIngress.model_validate(
        ModelPrLandingCompanionOutcome(
            kind="ERROR",
            op="derive",
            error_reason="no",
            repository=OTHER,
            pr_number=PR,
            head_sha=HEAD_1,
            correlation_id=companion_command_id(f"{OTHER}#{PR}", _COMMAND_ID),
        ).model_dump()
    )
    assert await restarted.handle(outcome) == []
    assert _raw(store) == before


async def test_no_companion_is_asked_for_when_a_parked_row_is_released() -> None:
    store = InMemoryPrLandingRowStore()
    handler, _ = _handler(_enforcing(), store=store)
    await _to_head_read(handler, OTHER, fact=_fact(draft=True))
    read = only_request(await handler.handle(_tick(later(5))))
    emitted = await handler.handle(answer(read, pr_state=_fact()))
    assert _states(emitted)[-1] is EnumPrLandingState.CHECKS_PENDING
    assert _commands(emitted) == []


# ------------------------------------------------- change control still blocks


class _ChangeControlOpen:
    async def classify(self, completed: Any, row: Any) -> Any:
        from omnimarket.nodes.node_pr_lifecycle_triage_compute.models.enum_head_check_verdict import (
            EnumHeadCheckVerdict,
        )
        from omnimarket.nodes.node_pr_lifecycle_triage_compute.models.model_head_check_verdict import (
            ModelHeadCheckVerdict,
        )

        return ModelHeadCheckVerdict(
            repository=completed.repository,
            pr_number=completed.pr_number,
            head_sha=completed.head_sha,
            verdict=EnumHeadCheckVerdict.CHANGE_CONTROL_OPEN,
        )


async def test_no_companion_is_asked_for_by_a_change_control_red_which_escalates() -> (
    None
):
    store = InMemoryPrLandingRowStore()
    handler = HandlerPrLandingOrchestrator(
        reducer=HandlerPrLandingReducer(),
        arm_gate=HandlerPrArmGate(),
        classifier=_ChangeControlOpen(),
        config=_enforcing(),
        store=store,
        gate_facts=passing_gate_facts(),
    )
    emitted, request = await _to_head_read(handler, OTHER)
    entries: set[int] = set()
    for minute in (5, 10, 15):
        assert request is not None
        out = await handler.handle(answer(request, check_runs=(_run(),)))
        emitted += out
        row = await _load(store)
        assert row.landing is not None
        assert row.landing.state is EnumPrLandingState.CHECKS_PENDING
        entries.add(row.landing.state_entry_generation)
        out = await handler.handle(_tick(later(minute)))
        emitted += out
        read = only_request(out)
        out = await handler.handle(answer(read, pr_state=_fact()))
        emitted += out
        (request,) = requests_in(out) or [None]
        if request is None:
            break
    assert len(entries) == 1
    assert _arms(emitted) == []
    assert _commands(emitted) == []
    late = await handler.handle(_tick(later(200)))
    agents = [e for e in late if isinstance(e, ModelPrLandingAgentNeeded)]
    assert [a.reason for a in agents] == [EnumPrLandingAgentReason.STALLED]


# ------------------------------------------------------------------- AC3


@pytest.mark.parametrize("repo", _REPOS)
async def test_without_companion_every_other_stop_holds_and_the_control_arms(
    repo: str,
) -> None:
    handler, _ = _handler(_enforcing())
    (arm,) = _arms(await _to_arm(handler, repo))
    assert arm.mode is EnumPrLandingGithubMode.ENFORCE


@pytest.mark.parametrize("repo", _REPOS)
@pytest.mark.parametrize(
    "run",
    [
        _run(conclusion="failure"),
        _run(status="in_progress", conclusion=None),
    ],
    ids=["red", "pending"],
)
async def test_without_companion_every_other_stop_holds_a_check(
    repo: str, run: ModelGithubCheckRunFact
) -> None:
    handler, _ = _handler(_enforcing())
    _, head_read = await _to_head_read(handler, repo)
    assert head_read is not None
    emitted = await handler.handle(answer(head_read, check_runs=(run,)))
    assert _arms(emitted) == []


@pytest.mark.parametrize("repo", _REPOS)
async def test_without_companion_every_other_stop_holds_an_unread_check(
    repo: str,
) -> None:
    handler, _ = _handler(_enforcing())
    _, head_read = await _to_head_read(handler, repo)
    assert head_read is not None
    assert _arms(await handler.handle(_failed(head_read))) == []


@pytest.mark.parametrize("repo", _REPOS)
async def test_without_companion_every_other_stop_holds_a_ledger_hold(
    repo: str,
) -> None:
    from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_gate_facts import (
        ModelPrLandingLedgerHold,
    )

    name = repo.split("/")[1]
    hold = ModelPrLandingLedgerHold(
        hold_id="2026-09-27T07:00:00Z-some-lane",
        repo=name,
        pr=f"{name}#{PR}",
        surface=None,
        until_at=None,
        raw_row=f"2026-09-27T07:00:00Z | HOLD | pr={name}#{PR} | hold it",
    )
    handler, _ = _handler(
        _enforcing(), facts=FixedGateFacts(holds=(hold,), pass_every_head=True)
    )
    # Only a draft or a grant holds a change (OMN-28628): the row is recorded.
    emitted = await _to_arm(handler, repo)
    assert len(_arms(emitted)) == 1
    recorded = [
        e.holds_without_force
        for e in emitted
        if isinstance(e, ModelPrLandingTransitioned) and e.holds_without_force
    ]
    assert recorded
    assert set(recorded) == {(f"hold_row:{hold.hold_id}",)}


@pytest.mark.parametrize("repo", _REPOS)
async def test_without_companion_every_other_stop_holds_a_missing_grant(
    repo: str,
) -> None:
    """A PR into main of a repository that needs a grant is never armed."""
    handler, _ = _handler(_enforcing(grant_free_repos=frozenset()))
    into_main = _fact().model_copy(update={"base_ref": "main"})
    emitted = await _to_arm(handler, repo, fact=into_main)
    assert _arms(emitted) == []
    reasons = [
        e.withheld_reason.split(":")[0]
        for e in emitted
        if isinstance(e, ModelPrLandingTransitioned) and e.withheld_reason
    ]
    assert reasons == ["grant_required"]


@pytest.mark.parametrize("repo", _REPOS)
@pytest.mark.parametrize("goal", ["missing", "old"])
async def test_without_companion_every_other_stop_holds_a_goal_judgment(
    repo: str, goal: str
) -> None:
    bound = timedelta(seconds=900)
    handler, _ = _handler(_enforcing(goal_fact_max_age=bound))
    read = only_request(await handler.handle(prompt(repo=repo)))
    if goal == "old":
        await admit_goal(handler, repo, PR, HEAD_1, at=T0 - bound - bound)
    emitted = await handler.handle(answer(read, pr_state=_fact()))
    head_read = only_request(emitted)
    emitted = await handler.handle(answer(head_read, check_runs=(_run(),)))
    assert _arms(emitted) == []


@pytest.mark.parametrize("repo", _REPOS)
async def test_without_companion_every_other_stop_holds_another_head(
    repo: str,
) -> None:
    handler, _ = _handler(_enforcing())
    _, head_read = await _to_head_read(handler, repo)
    assert head_read is not None
    other = answer(head_read, check_runs=(_run(HEAD_2),)).model_copy(
        update={"head_sha": HEAD_2}
    )
    assert _arms(await handler.handle(other)) == []


@pytest.mark.parametrize("repo", _REPOS)
async def test_without_companion_every_other_stop_holds_a_draft(repo: str) -> None:
    handler, _ = _handler(_enforcing())
    emitted, head_read = await _to_head_read(handler, repo, fact=_fact(draft=True))
    assert head_read is None
    assert _states(emitted)[-1] is EnumPrLandingState.PARKED


@pytest.mark.parametrize("repo", _REPOS)
async def test_without_companion_every_other_stop_holds_the_kill_switch(
    repo: str,
) -> None:
    policy = ModelArmGatePolicy(action_mode=EnumArmActionMode.ENFORCE, kill_switch=True)
    handler, _ = _handler(_enforcing(arm_policy=policy))
    assert _arms(await _to_arm(handler, repo)) == []


@pytest.mark.parametrize("repo", _REPOS)
async def test_without_companion_every_other_stop_holds_the_mode_that_only_decides(
    repo: str,
) -> None:
    modes = dict.fromkeys(_REPOS, EnumPrLandingGithubMode.DRY_RUN)
    handler, _ = _handler(_config(github_mode_by_repository=modes))
    (arm,) = _arms(await _to_arm(handler, repo))
    assert arm.mode is EnumPrLandingGithubMode.DRY_RUN


class _ProofUnread(FixedGateFacts):
    """Holds are read; the lab proof is not."""

    async def read(
        self, repository: str, pr_number: int, head_sha: str, now: datetime
    ) -> ModelPrLandingGateFacts:
        facts = await super().read(repository, pr_number, head_sha, now)
        return facts.model_copy(
            update={
                "lab_state": EnumPrLandingFactState.UNKNOWN,
                "lab_passes": (),
                "unknown_detail": "proof relation unreadable",
            }
        )


@pytest.mark.parametrize(
    ("facts", "reason"),
    [
        (FixedGateFacts(lab_heads=("9" * 40,)), "lab_pass_missing"),
        (_ProofUnread(pass_every_head=True), "lab_pass_unknown"),
    ],
    ids=["missing", "unread"],
)
async def test_without_companion_every_other_stop_holds_the_lab_proof(
    facts: FixedGateFacts, reason: str
) -> None:
    """omnimarket, which the contract calls proof-required."""
    handler, _ = _handler(_enforcing(), facts=facts)
    emitted = await _to_arm(handler, EXEMPT)
    assert _arms(emitted) == []
    reasons = [
        e.withheld_reason
        for e in emitted
        if isinstance(e, ModelPrLandingTransitioned) and e.withheld_reason
    ]
    assert [r.split(":")[0] for r in reasons] == [reason]


def test_without_companion_every_other_stop_holds_the_declared_modes() -> None:
    """The mode per repository, the queue list and the prompted list are as before."""
    config = load_contract_config()
    assert config.github_mode is EnumPrLandingGithubMode.DRY_RUN
    assert set(config.github_mode_by_repository) == {EXEMPT}
    assert config.queue_repos == {"OmniNode-ai/omnibase_infra"}
    assert config.observed_prompt_repos == {EXEMPT, "OmniNode-ai/omnibase_infra"}
    assert config.dry_run_operations == {
        EnumPrLandingGithubOperation.RERUN_RUNS,
        EnumPrLandingGithubOperation.UPDATE_BRANCH,
        EnumPrLandingGithubOperation.DISARM,
    }


@pytest.mark.parametrize("state", _OLD_STATES)
async def test_old_companion_state_is_held_by_name_in_every_decision(
    state: EnumPrLandingState, caplog: pytest.LogCaptureFixture
) -> None:
    """A tick, a late outcome, a late read and a late failure each say why."""
    store = _seed(_old_row(state))
    handler, _ = _handler(_enforcing(), store=store)
    outcome = ModelPrLandingCompanionOutcomeIngress.model_validate(
        ModelPrLandingCompanionOutcome(
            kind="ERROR",
            op="derive",
            error_reason="no",
            repository=OTHER,
            pr_number=PR,
            head_sha=HEAD_1,
            correlation_id=companion_command_id(f"{OTHER}#{PR}", _COMMAND_ID),
        ).model_dump()
    )

    async def decision(message: Any) -> list[BaseModel]:
        caplog.clear()
        with caplog.at_level("INFO"):
            emitted = await handler.handle(message)
        assert _OLD_PHRASE in caplog.text, type(message).__name__
        return emitted

    read = only_request(await decision(_tick(later(1))))
    # A tick while that read is out asks for nothing more (OMN-28437).
    assert requests_in(await decision(_tick(later(2)))) == []
    await decision(outcome)
    assert requests_in(await decision(answer(read, pr_state=_fact()))) == []
    # A later interval asks again; that read is the one that fails.
    queued = only_request(await decision(_tick(later(4))))
    await decision(_failed(queued))
