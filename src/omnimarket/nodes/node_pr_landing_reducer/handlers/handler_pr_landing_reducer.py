# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerPrLandingReducer: the pure transition function of the PR landing FSM.

Definition-B: ``handle(ModelPrLandingReduceInput) -> ModelPrLandingReduceOutput``.
No clock (time comes from the observation), no I/O, no language model. It
applies the 43 rows of revision 1 of plan section 5.1 (section 3 of the
model-checked revision), as frozen in tests/fixtures/pr_landing/
fsm_transitions.yaml and the orchestrator contract's ``state_machine``.

The order the rows are applied in:

1. A MERGED row drops everything. A CLOSED row takes only the
   ``closed_episode_rules`` (rows 13, 16, 39, 40, 41); the rest drop.
2. The completion-bound expiry applies only when its (episode,
   state_entry_generation) equals the row's and the row is not PARKED
   (R2a, R2b); otherwise it is dropped (row 43).
3. No companion is asked for (OMN-28627): every companion outcome or fact is
   dropped in every state. A row stored in a companion wait is held by name:
   only a new head, a close or a merge takes it out.
4. merged and closed are exempt from the head-match rule (rows 37, 38). closed,
   like every snapshot, applies only when newer by the ordering key (F2).
5. The evaluation runs only in OBSERVED (rows 4 to 8). OBSERVED is evaluated
   at once, so any other head-bound observation there is dropped.
6. A push applies only when it names a head other than ``head_sha`` and is
   newer by the ordering key (row 1, F1); it disarms if armed (R4).
7. Every other observation must name the row's head (the head-match drop
   rule), and a snapshot must be newer by the ordering key (row 2, F2).

Each applied row increments seq. Changes to state, head or episode advance
state_entry_generation and set entered_state_at from the observation (R2b).
The outbox cancels opposite unsent arm and disarm intents (F6). Drafts,
holds and head changes disarm even on reopen (P1, F3, R4). A pre-write
gate refusal clears the pending arm and schedules a new read. It sends
no disarm because GitHub never received the mutation.

The table's companion rows stay declared, and are not taken.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Literal

from omnimarket.events.pr_head_check.enum_head_check_verdict import (
    EnumHeadCheckVerdict,
)
from omnimarket.events.pr_landing.enum_pr_landing_agent_reason import (
    EnumPrLandingAgentReason,
)
from omnimarket.events.pr_landing.enum_pr_landing_arm_method import (
    EnumPrLandingArmMethod,
)
from omnimarket.events.pr_landing.enum_pr_landing_intent_kind import (
    EnumPrLandingIntentKind,
)
from omnimarket.events.pr_landing.enum_pr_landing_observation_kind import (
    EnumPrLandingObservationKind,
)
from omnimarket.events.pr_landing.enum_pr_landing_state import (
    EnumPrLandingState,
)
from omnimarket.events.pr_landing.model_pr_landing_check_attempt import (
    ModelPrLandingCheckAttempt,
)
from omnimarket.events.pr_landing.model_pr_landing_intent import (
    ModelPrLandingIntent,
)
from omnimarket.events.pr_landing.model_pr_landing_observation import (
    SNAPSHOT_KINDS,
    ModelPrLandingObservation,
)
from omnimarket.events.pr_landing.model_pr_landing_state import (
    ModelPrLandingBudgets,
    ModelPrLandingState,
)
from omnimarket.nodes.node_pr_landing_reducer.models.model_pr_landing_reduce_input import (
    ModelPrLandingReduceInput,
)
from omnimarket.nodes.node_pr_landing_reducer.models.model_pr_landing_reduce_output import (
    ModelPrLandingReduceOutput,
)

_S = EnumPrLandingState
_K = EnumPrLandingObservationKind
_I = EnumPrLandingIntentKind
_V = EnumHeadCheckVerdict
_R = EnumPrLandingAgentReason

# The triggers taken by the rows out of CLOSED. They are not core FSM edges
# (omnibase_core refuses an edge out of a terminal state); the orchestrator
# applies them outside the FSM, and the transitioned event carries these names.
CLOSED_EPISODE_TRIGGERS: dict[str, str] = {
    "39": "closed_reopened",
    "40": "closed_closed",
    "41": "closed_merged",
}

# The drop codes a dropped_reason starts with: a drop_rules row, or one of these.
DROP_HEAD_MATCH = "head_match"
DROP_TERMINAL = "terminal"
DROP_NO_ROW = "no_row"
DROP_PROMPT = "prompt"
DROP_COMPANION = "companion"

# The waits of the removed companion step: a stored row in one is held by name.
_OLD_COMPANION_WAITS = frozenset({_S.COMPANION_PENDING, _S.COMPANION_OPEN})
OLD_COMPANION_WAIT_REASON = "old companion state, not supported any more"
_LEAVES_OLD_STATE = frozenset({_K.MERGED, _K.CLOSED, _K.PUSHED})
_COMPANION_KINDS = frozenset(
    {
        _K.COMPANION_OUTCOME,
        _K.COMPANION_MERGED,
        _K.COMPANION_CONFLICTING,
        _K.COMPANION_CLOSED,
    }
)

_PARKS_ON_DRAFT_OR_HOLD = frozenset({_S.CHECKS_PENDING, _S.READY, _S.ARMED})
_DRAFT_OR_HOLD = frozenset({_K.CONVERTED_TO_DRAFT, _K.HOLD_APPLIED})
_READY_OR_UNHOLD = frozenset({_K.READY_FOR_REVIEW, _K.HOLD_LIFTED, _K.TITLE_EDITED})
_PRODUCT_ARMS = frozenset({_I.GITHUB_ARM, _I.GITHUB_ENQUEUE})
_RERUNNABLE = frozenset({_V.TIMED_OUT, _V.RUNNER_INFRA, _V.CANCELLED})
_UPDATE_BRANCH = frozenset({_V.STALE_CALLER_PIN, _V.BEHIND_REQUIRED})
_POLL = "after_poll_interval"


@dataclass(frozen=True)
class _Move:
    """One applied row: the trigger, the target, the row changes, the intents."""

    trigger: str
    to: EnumPrLandingState
    changes: dict[str, Any] = field(default_factory=dict)
    intents: tuple[ModelPrLandingIntent, ...] = ()


@dataclass(frozen=True)
class _Drop:
    code: str
    why: str


_Step = _Move | _Drop


class HandlerPrLandingReducer:
    """Maps (row, observation) to the next row, the edge taken and the intents."""

    @property
    def handler_type(self) -> Literal["NODE_HANDLER"]:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> Literal["REDUCER"]:
        return "REDUCER"

    def handle(self, request: ModelPrLandingReduceInput) -> ModelPrLandingReduceOutput:
        obs = request.observation
        row = request.state or _first_sight(obs)
        step = _decide(row, obs)
        if isinstance(step, _Drop):
            return ModelPrLandingReduceOutput(
                state=row, dropped_reason=f"{step.code}: {step.why}"
            )
        return ModelPrLandingReduceOutput(
            state=_apply(row, obs, step), trigger=step.trigger, intents=step.intents
        )


# --- the rows ---------------------------------------------------------------


def _decide(row: ModelPrLandingState, obs: ModelPrLandingObservation) -> _Step:
    if row.state is _S.MERGED:
        return _Drop(DROP_TERMINAL, "MERGED is final")
    kind = obs.kind
    if row.state in _OLD_COMPANION_WAITS and kind not in _LEAVES_OLD_STATE:
        return _Drop(DROP_COMPANION, OLD_COMPANION_WAIT_REASON)
    if kind in _COMPANION_KINDS:
        return _Drop(DROP_COMPANION, "companion facts are not supported any more")
    if row.state is _S.CLOSED:
        return _closed_episode(row, obs)
    if kind is _K.BOUND_EXPIRED:
        return _bound_expired(row, obs)
    if kind is _K.MERGED:
        return _Move("merged", _S.MERGED, _merged_changes(row, obs))
    if kind is _K.CLOSED:
        if not _newer(row, obs):
            return _Drop("2", "closed not newer by the ordering key")
        return _Move("closed", _S.CLOSED, {"source_seq": obs.source_seq})
    if kind is _K.EVALUATION:
        if row.state is not _S.OBSERVED:
            return _Drop(
                DROP_NO_ROW, f"evaluation applies only in OBSERVED, not {row.state}"
            )
        return _evaluate(row, obs)
    if kind is _K.PUSHED:
        return _pushed(row, obs)
    if row.state is _S.OBSERVED and kind is not _K.REOPENED:
        return _Drop(
            DROP_NO_ROW, "OBSERVED is evaluated at once; nothing else applies there"
        )
    if obs.head_sha is None or obs.head_sha != row.head_sha:
        return _Drop(DROP_HEAD_MATCH, "the observation is not about the row's head")
    if kind in SNAPSHOT_KINDS and not _newer(row, obs):
        return _Drop("2", "a snapshot at the row's head not newer by the ordering key")
    if kind is _K.REOPENED:
        return _snapshot_move("reopened", _S.OBSERVED, row, obs)
    if kind in _DRAFT_OR_HOLD:
        return _draft_or_hold(row, obs)
    if kind in _READY_OR_UNHOLD:
        return _ready_or_unhold(row, obs)
    if kind is _K.HEAD_CHECKS:
        return _verdict(row, obs)
    if kind is _K.ARMED_CONFIRMED and row.state is _S.READY:
        return _Move("armed_confirmed", _S.ARMED)
    if kind is _K.GATE_WITHHELD and row.state is _S.READY and row.armed is not None:
        # The writer refused before mutation. Recheck this head after the poll
        # interval, without disarming GitHub or retrying the original command.
        read = _intent(row, _I.GITHUB_READ_HEAD_CHECKS, detail=_POLL)
        return _Move("gate_withheld", _S.CHECKS_PENDING, {"armed": None}, (read,))
    if kind is _K.DISARMED and row.state is _S.ARMED:
        return _Move("disarmed", _S.CHECKS_PENDING, {"armed": None})
    return _Drop(DROP_NO_ROW, f"no row for {kind} in {row.state}")


def _closed_episode(row: ModelPrLandingState, obs: ModelPrLandingObservation) -> _Step:
    """The rows out of CLOSED (G5, F10, R1, R4): a terminal for its episode only."""
    kind = obs.kind
    if kind is _K.MERGED:
        changes = {**_merged_changes(row, obs), "episode": row.episode + 1}
        return _Move(CLOSED_EPISODE_TRIGGERS["41"], _S.MERGED, changes)
    if kind is _K.BOUND_EXPIRED:
        return _Drop("43", "no completion bound in CLOSED")
    if kind not in SNAPSHOT_KINDS:
        return _Drop(DROP_TERMINAL, f"CLOSED takes no {kind}")
    if obs.head_sha is None and kind is not _K.CLOSED:
        return _Drop(DROP_PROMPT, "a snapshot names its head; read the PR first")
    if not _newer(row, obs):
        return _Drop("2", "a snapshot not newer by the ordering key")
    if kind is _K.CLOSED:
        trigger = CLOSED_EPISODE_TRIGGERS["40"]
        return _Move(trigger, _S.CLOSED, {"source_seq": obs.source_seq})
    move = _snapshot_move(CLOSED_EPISODE_TRIGGERS["39"], _S.OBSERVED, row, obs)
    return _Move(
        move.trigger,
        move.to,
        {**move.changes, "episode": row.episode + 1},
        move.intents,
    )


def _bound_expired(row: ModelPrLandingState, obs: ModelPrLandingObservation) -> _Step:
    """Rows 42 and 43: the bound is tied to the state entry it was set for."""
    if row.state is _S.PARKED:
        return _Drop("43", "PARKED has no completion bound")
    entry = (obs.episode, obs.state_entry_generation)
    if entry != (row.episode, row.state_entry_generation):
        return _Drop("43", f"the expiry is for entry {entry}, not this one")
    stalled = _agent(row, _R.STALLED, row.state.value)
    return _Move("completion_bound_expired", _S.NEEDS_AGENT, intents=(stalled,))


def _evaluate(row: ModelPrLandingState, obs: ModelPrLandingObservation) -> _Step:
    """Rows 4 and 8: OBSERVED's evaluation parks the row or reads its checks."""
    if row.draft or row.held or not row.ticket_ids or not obs.base_served:
        changes, intents = _disarm(row)
        return _Move("evaluated_parked", _S.PARKED, changes, intents)
    read = _intent(row, _I.GITHUB_READ_HEAD_CHECKS)
    return _Move("evaluated_checks_required", _S.CHECKS_PENDING, intents=(read,))


def _pushed(row: ModelPrLandingState, obs: ModelPrLandingObservation) -> _Step:
    """Row 1: a new head, newer by the ordering key (F1), disarming if armed (R4)."""
    if obs.head_sha is None or obs.source_seq is None:
        return _Drop(DROP_PROMPT, "a push prompt carries no head or key; read the PR")
    if obs.head_sha == row.head_sha:
        if not _newer(row, obs):
            return _Drop(
                "2", "a snapshot at the row's head not newer by the ordering key"
            )
        return _Drop(DROP_NO_ROW, "a push at the row's head is not a new head")
    if not _newer(row, obs):
        return _Drop(DROP_HEAD_MATCH, "another head, not newer by the ordering key")
    return _snapshot_move("pushed", _S.OBSERVED, row, obs)


def _draft_or_hold(row: ModelPrLandingState, obs: ModelPrLandingObservation) -> _Step:
    """Rows 20, 22 and 36 (F3): park the waiting states; disarm in NEEDS_AGENT."""
    if row.state in _PARKS_ON_DRAFT_OR_HOLD:
        return _snapshot_move(obs.kind.value, _S.PARKED, row, obs)
    if row.state is _S.NEEDS_AGENT:
        return _snapshot_move(obs.kind.value, _S.NEEDS_AGENT, row, obs)
    return _Drop(DROP_NO_ROW, f"no {obs.kind} row in {row.state}")


def _ready_or_unhold(row: ModelPrLandingState, obs: ModelPrLandingObservation) -> _Step:
    """Rows 21 and 23 (R1, R2c): re-evaluate once neither draft nor held."""
    draft, held = _read_flags(row, obs)
    if row.state is _S.PARKED:
        if draft or held:
            return _Drop(DROP_NO_ROW, "the snapshot leaves the row draft or held")
        return _snapshot_move(obs.kind.value, _S.OBSERVED, row, obs)
    recorded = row.draft or row.held
    if (
        row.state is _S.NEEDS_AGENT
        and obs.kind is not _K.TITLE_EDITED
        and recorded
        and not (draft or held)
    ):
        return _snapshot_move(obs.kind.value, _S.OBSERVED, row, obs)
    return _Drop(DROP_NO_ROW, f"no {obs.kind} row in {row.state} for this snapshot")


def _verdict(row: ModelPrLandingState, obs: ModelPrLandingObservation) -> _Step:
    """Rows 24 to 33: one head-check verdict in CHECKS_PENDING.

    change_control_open takes the pending row: it blocks, polls and escalates at
    the state's completion bound.
    """
    if row.state is not _S.CHECKS_PENDING:
        return _Drop(
            DROP_NO_ROW, f"a verdict applies only in CHECKS_PENDING, not {row.state}"
        )
    expected = {a.check: a.attempt for a in row.expected_attempts}
    if any(a.attempt < expected.get(a.check, 0) for a in obs.check_attempts):
        read = _intent(row, _I.GITHUB_READ_HEAD_CHECKS)
        return _Move("verdict_stale_attempt", _S.CHECKS_PENDING, intents=(read,))
    verdict = obs.verdict
    if verdict is _V.GREEN:
        if row.draft or row.held:
            return _Move("verdict_green_draft_or_held", _S.PARKED)
        if obs.arm_method is None:
            return _Move("verdict_green", _S.READY)
        queue = obs.arm_method is EnumPrLandingArmMethod.QUEUE
        kind = _I.GITHUB_ENQUEUE if queue else _I.GITHUB_ARM
        arm = _intent(row, kind)
        return _Move("verdict_green", _S.READY, {"armed": obs.arm_method}, (arm,))
    if verdict is _V.CHANGE_CONTROL_STALE or verdict in _RERUNNABLE:
        spent = set(row.budgets.rerun_checks) & set(obs.rerun_checks)
        if spent:
            return _real_red(row, f"re-run budget spent: {', '.join(sorted(spent))}")
        trigger = (
            "verdict_change_control_stale_budget_left"
            if verdict is _V.CHANGE_CONTROL_STALE
            else "verdict_rerunnable_budget_left"
        )
        return _Move(trigger, _S.CHECKS_PENDING, *_rerun(row, obs))
    if verdict in _UPDATE_BRANCH:
        left = row.budgets.update_branch_left
        if left == 0:
            return _real_red(row, "update-branch budget spent")
        budgets = row.budgets.model_copy(update={"update_branch_left": left - 1})
        update = _intent(row, _I.GITHUB_UPDATE_BRANCH)
        return _Move(
            "verdict_update_branch", _S.CHECKS_PENDING, {"budgets": budgets}, (update,)
        )
    if verdict is _V.PRODUCT_FAILED:
        return _real_red(row, "product_failed")
    read = _intent(row, _I.GITHUB_READ_HEAD_CHECKS, detail=_POLL)
    return _Move("verdict_pending", _S.CHECKS_PENDING, intents=(read,))


# --- helpers ----------------------------------------------------------------


def _first_sight(obs: ModelPrLandingObservation) -> ModelPrLandingState:
    """The initial OBSERVED row with no head: any snapshot's head is new to it."""
    return ModelPrLandingState(
        repository=obs.repository,
        pr_number=obs.pr_number,
        state=_S.OBSERVED,
        seq=0,
        entered_state_at=obs.observed_at,
        landing_key=obs.landing_key,
    )


def _newer(row: ModelPrLandingState, obs: ModelPrLandingObservation) -> bool:
    return obs.source_seq is not None and obs.source_seq > row.source_seq


def _merged_changes(
    row: ModelPrLandingState, obs: ModelPrLandingObservation
) -> dict[str, Any]:
    """Only a newer PR snapshot can supply a different head at merge."""
    if not _newer(row, obs):
        return {}
    return {"source_seq": obs.source_seq, "head_sha": obs.head_sha or row.head_sha}


def _read_flags(
    row: ModelPrLandingState, obs: ModelPrLandingObservation
) -> tuple[bool, bool]:
    """The draft and held values after the snapshot: read, stated by the kind, or kept."""
    implied_draft = {_K.CONVERTED_TO_DRAFT: True, _K.READY_FOR_REVIEW: False}
    implied_held = {_K.HOLD_APPLIED: True, _K.HOLD_LIFTED: False}
    draft = (
        obs.draft if obs.draft is not None else implied_draft.get(obs.kind, row.draft)
    )
    held = obs.held if obs.held is not None else implied_held.get(obs.kind, row.held)
    return draft, held


def _snapshot_move(
    trigger: str,
    to: EnumPrLandingState,
    row: ModelPrLandingState,
    obs: ModelPrLandingObservation,
) -> _Move:
    """Apply a snapshot: head, key, flags and tickets; a new head resets its budgets.

    Disarms when armed and the snapshot moves the head (R4) or leaves the row
    draft or held (F3).
    """
    draft, held = _read_flags(row, obs)
    changes: dict[str, Any] = {
        "source_seq": obs.source_seq,
        "draft": draft,
        "held": held,
    }
    # A full PR snapshot can remove the last ticket. Sparse prompts may omit it.
    if obs.ticket_ids or (obs.draft is not None and obs.held is not None):
        changes["ticket_ids"] = obs.ticket_ids
    new_head = obs.head_sha is not None and obs.head_sha != row.head_sha
    if new_head:
        changes["head_sha"] = obs.head_sha
        changes["budgets"] = row.budgets.model_copy(
            update={
                "update_branch_left": ModelPrLandingBudgets().update_branch_left,
                "rerun_checks": (),
            }
        )
        changes["expected_attempts"] = ()
        changes["merge_state"] = None
    intents: tuple[ModelPrLandingIntent, ...] = ()
    if new_head or draft or held:
        disarm_changes, intents = _disarm(row)
        changes.update(disarm_changes)
    return _Move(trigger, to, changes, intents)


def _disarm(
    row: ModelPrLandingState,
) -> tuple[dict[str, Any], tuple[ModelPrLandingIntent, ...]]:
    """Disarm if armed, where armed means (R4) an arm queued in the outbox, sent
    and not yet answered, or confirmed: ``armed`` set, an unsent arm of the
    product PR in the outbox, or the row in ARMED (row 36 always disarms).
    """
    queued = any(q.target_pr is None and q.kind in _PRODUCT_ARMS for q in row.outbox)
    if row.armed is None and row.state is not _S.ARMED and not queued:
        return {}, ()
    return {"armed": None}, (_intent(row, _I.GITHUB_DISARM),)


def _rerun(
    row: ModelPrLandingState, obs: ModelPrLandingObservation
) -> tuple[dict[str, Any], tuple[ModelPrLandingIntent, ...]]:
    """F7: re-run the named runs and record the attempt each re-run starts."""
    read_attempts = {a.check: a.attempt for a in obs.check_attempts}
    expected = {a.check: a.attempt for a in row.expected_attempts}
    for check in obs.rerun_checks:
        expected[check] = read_attempts.get(check, 1) + 1
    budgets = row.budgets.model_copy(
        update={"rerun_checks": (*row.budgets.rerun_checks, *obs.rerun_checks)}
    )
    changes = {
        "budgets": budgets,
        "expected_attempts": tuple(
            ModelPrLandingCheckAttempt(check=c, attempt=a)
            for c, a in sorted(expected.items())
        ),
    }
    rerun = _intent(row, _I.GITHUB_RERUN, check_runs=obs.rerun_checks)
    return changes, (rerun,)


def _real_red(row: ModelPrLandingState, detail: str) -> _Move:
    red = _agent(row, _R.REAL_RED, f"checks: {detail}")
    return _Move("verdict_real_red", _S.NEEDS_AGENT, intents=(red,))


def _agent(
    row: ModelPrLandingState, reason: EnumPrLandingAgentReason, detail: str | None
) -> ModelPrLandingIntent:
    return _intent(row, _I.AGENT_NEEDED, agent_reason=reason, detail=detail)


def _intent(
    row: ModelPrLandingState, kind: EnumPrLandingIntentKind, **fields: Any
) -> ModelPrLandingIntent:
    return ModelPrLandingIntent(
        kind=kind,
        repository=row.repository,
        pr_number=row.pr_number,
        head_sha=row.head_sha,
        **fields,
    )


_CANCELS = {
    _I.GITHUB_DISARM: _PRODUCT_ARMS,
    **{kind: frozenset({_I.GITHUB_DISARM}) for kind in _PRODUCT_ARMS},
}


def _enqueue(
    outbox: tuple[ModelPrLandingIntent, ...], intents: Iterable[ModelPrLandingIntent]
) -> tuple[ModelPrLandingIntent, ...]:
    """F6: opposing intents cancel only unsent commands for the product PR."""
    queued = list(outbox)
    for new in intents:
        if new.target_pr is None and (cancel := _CANCELS.get(new.kind)):
            queued = [
                q for q in queued if q.target_pr is not None or q.kind not in cancel
            ]
        queued.append(new)
    return tuple(queued)


def _apply(
    row: ModelPrLandingState, obs: ModelPrLandingObservation, move: _Move
) -> ModelPrLandingState:
    """The next row: changes, target, seq, the state-entry generation and the outbox."""
    data: dict[str, Any] = {**dict(row), **move.changes, "state": move.to}
    entered = (
        move.to is not row.state
        or data["head_sha"] != row.head_sha
        or data["episode"] != row.episode
    )
    data["seq"] = row.seq + 1
    if entered:
        data["state_entry_generation"] = row.state_entry_generation + 1
        data["entered_state_at"] = obs.observed_at
    queued = row.outbox
    if obs.kind is _K.GATE_WITHHELD:
        # A fresh PR read may revoke authorization before the command is sent.
        queued = tuple(
            i for i in queued if i.target_pr is not None or i.kind not in _PRODUCT_ARMS
        )
    data["outbox"] = _enqueue(queued, move.intents)
    return ModelPrLandingState.model_validate(data)


__all__: list[str] = [
    "CLOSED_EPISODE_TRIGGERS",
    "DROP_COMPANION",
    "DROP_HEAD_MATCH",
    "DROP_NO_ROW",
    "DROP_PROMPT",
    "DROP_TERMINAL",
    "HandlerPrLandingReducer",
]
