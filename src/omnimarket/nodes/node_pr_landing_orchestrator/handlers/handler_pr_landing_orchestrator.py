# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerPrLandingOrchestrator: the PR landing workflow's orchestrator (OMN-19829).

The delegation pattern (node_delegation_orchestrator): one handler instance
serves every route of the contract; each consumed message is one leg against
the ``state_io`` row keyed ``landing_key`` in table ``pr_landing_workflow_state``;
the leg's typed emissions are published by class name through the contract's
``published_events`` (the runtime's in-row outbox publishes them from the
committed row, at least once).

The leg logic is :func:`...orchestration.core.run_leg`. This class only binds it
to a row store under compare-and-set with retry: the runtime's ``state_io``
seam when a dispatch has bound its rows, the in-memory store otherwise.

OMN-20866: by default the config is the contract's ``landing_config`` block
(:mod:`...orchestration.contract_config`) and the head-check classifier is
node_pr_lifecycle_triage_compute's ``classify_head_checks``
(:mod:`...orchestration.head_checks`). The ledger gate facts every green head is
checked against before an arm are read from the lab projections
(:mod:`...orchestration.gate_facts_reader`) the contract's
``landing_gate_facts`` block names.

OMN-28609, the one-target window: with the stored setting ``landing_window``
active (or unreadable), the only enforced write a leg may emit is the one squash
its grant names. The grant is a part of that one document, and the dispatch
carries the revision it was read at. This handler makes the window row from the
grant: it ends the earlier row, keeps a copy of it, then opens the next number;
an earlier number that is not settled is never replaced. Every other arm is
withheld with its reason and every other enforced write is dropped. The row
remembers the dispatch in a field no stale recovery clears, and while it is
unsettled no write for the change goes out. How it ended is read from the window
row, its kept copy and the number's record, never from the flight field. This
node reads no GitHub: the writing part judges the branch tip and the gates.

OMN-20127: the compose runtime calls :meth:`HandlerPrLandingOrchestrator.handle_async`
(it prefers that entrypoint when the class declares it) and publishes the events
of the ``ModelHandlerOutput`` it returns. A bare ``list`` from ``handle`` is a
def-B fan-out sequence, which omnibase_infra ``handler_wiring`` drops while the
fan-out seam flag is off, so without this entrypoint the state_io outbox captured
nothing and every row waited on a GitHub read that was never sent.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4, uuid5

from omnibase_core.models.dispatch.model_handler_output import ModelHandlerOutput
from pydantic import BaseModel, ValidationError

from omnimarket.enums.enum_pr_landing_withheld_reason import (
    EnumPrLandingWithheldReason,
)
from omnimarket.events.pr_landing.enum_pr_landing_observation_kind import (
    EnumPrLandingObservationKind,
)
from omnimarket.events.pr_landing.model_pr_landing_observation import (
    ModelPrLandingObservation,
    landing_key,
)
from omnimarket.events.pr_landing_github.enum_pr_landing_github_failure_reason import (
    EnumPrLandingGithubFailureReason,
)
from omnimarket.events.pr_landing_github.enum_pr_landing_github_mode import (
    EnumPrLandingGithubMode,
)
from omnimarket.events.pr_landing_github.enum_pr_landing_github_operation import (
    EnumPrLandingGithubOperation,
)
from omnimarket.events.pr_landing_github.model_pr_landing_github_request import (
    ModelPrLandingGithubRequest,
)
from omnimarket.handlers.pr_landing_window_rules import (
    grant_fit,
    read_window_document,
    window_row_step,
)
from omnimarket.models.pr_landing_window.enum_pr_landing_window_refusal import (
    EnumPrLandingWindowRefusal,
)
from omnimarket.models.pr_landing_window.enum_pr_landing_window_row_step import (
    EnumPrLandingWindowRowStep,
)
from omnimarket.models.pr_landing_window.enum_pr_landing_window_state import (
    EnumPrLandingWindowState,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_grant import (
    ModelPrLandingWindowGrant,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_membership import (
    ModelPrLandingWindowMembership,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_row import (
    ModelPrLandingWindowRow,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_setting import (
    ModelPrLandingWindowSetting,
    ModelPrLandingWindowStoredSetting,
)
from omnimarket.nodes.node_pr_arm_gate_compute.handlers.handler_arm_gate import (
    HandlerPrArmGate,
)
from omnimarket.nodes.node_pr_landing_github_effect.protocols import (
    ProtocolPrLandingWindowStore,
)
from omnimarket.nodes.node_pr_landing_orchestrator.container.container_inmemory import (
    STORED_GOAL_BINDING,
    bind_reducer,
    bind_row_store,
    bind_window_store,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.enum_pr_landing_intent_kind import (
    EnumPrLandingIntentKind,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_ingress import (
    ModelPrLandingGithubCompletedIngress,
    ModelPrLandingGithubFailedIngress,
    PrLandingOrchestratorInput,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_workflow_row import (
    ModelPrLandingWorkflowRow,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.contract_config import (
    load_contract_config,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.core import (
    PrLandingOrchestratorConfig,
    PrLandingOrchestratorPorts,
    PrLandingStepResult,
    _finish,
    _Leg,
    _withhold_arm,
    match_in_flight,
    run_leg,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.gate_facts_reader import (
    ProjectionGateFactsReader,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.head_checks import (
    TriageHeadCheckClassifier,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.outbox import (
    PR_LANDING_NAMESPACE,
    is_product_arm,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.ports import (
    ProtocolPrLandingArmGate,
    ProtocolPrLandingGateFacts,
    ProtocolPrLandingGoalBinding,
    ProtocolPrLandingHeadCheckClassifier,
    ProtocolPrLandingReducer,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.row_store import (
    ProtocolPrLandingRowStore,
    read_active_state_io_rows,
    run_with_cas_retry,
)
from omnimarket.nodes.node_pr_landing_orchestrator.state_codec import (
    shared_state_io_store,
)

logger = logging.getLogger(__name__)

_READ_OPERATIONS = frozenset(
    {
        EnumPrLandingGithubOperation.READ_HEAD_CHECKS,
        EnumPrLandingGithubOperation.READ_PR_STATE,
        # Changes nothing on the source host: never held back by the window.
        EnumPrLandingGithubOperation.SETTLE_WINDOW,
    }
)
_UNSETTLED = (None, "uncertain")
# One pass per write the settlement rule can ask for, then the last read.
_SETTLE_STEPS = ("claim", "take_uncertain", "read")
_MERGED_SOURCE = "internal:pr-landing-window"

WindowSettingReader = Callable[[], ModelPrLandingWindowStoredSetting | None]
WindowStoreSource = Callable[
    [ModelPrLandingWindowSetting], ProtocolPrLandingWindowStore
]


def read_window_setting() -> ModelPrLandingWindowStoredSetting | None:
    """The stored ``landing_window`` and its revision; None only when there is no such record."""
    return read_window_document(ModelPrLandingWindowSetting)


# --- how a dispatch ended (pure) --------------------------------------------


def window_settlement(
    event: str,
    record_outcome: str | None,
    row_state: str | None,
    same_dispatch: bool,
    has_commit: bool,
) -> str:
    """How a window event ends a dispatch: ordered rules, the first that applies.

    event is "answered", "recovery" or "not_mine". record_outcome is the outcome word of
    the dispatch record, or None when no record was read. row_state is the state of the
    row of this number (current or kept copy), or None. same_dispatch says, with a record,
    that the record is this dispatch's; without one, that the current row is this number's
    and this change's. has_commit says the row names a merge commit of this dispatch.

    1. event not_mine: "wait".
    2. record_outcome None: "claim" when row_state is open and same_dispatch and event is
       recovery. Otherwise "wait" when row_state is consumed, may_be_sent, uncertain or
       reconciled: a claim writes the record and the row together, so the record was read
       before the claim and nothing is proven either way. Otherwise "ended".
    3. record_outcome refused, or not same_dispatch: "refused".
    4. row_state unsent: "ended".
    5. row_state reconciled: "merged" when has_commit, else "uncertain".
    6. row_state closed: "merged" when has_commit, else "ended".
    7. row_state consumed: "uncertain" on recovery, else "wait". A cleared flight proves
       nothing about a sender: recovery leaves a consumed row consumed, never unsent.
    8. row_state may_be_sent: "take_uncertain" on recovery, else "wait".
    9. anything else: "uncertain"."""
    if event == "not_mine":
        return "wait"
    if record_outcome is None:
        if row_state == "open" and same_dispatch and event == "recovery":
            return "claim"
        if row_state in ("consumed", "may_be_sent", "uncertain", "reconciled"):
            return "wait"
        return "ended"
    if record_outcome == "refused" or not same_dispatch:
        return "refused"
    if row_state == "unsent":
        return "ended"
    if row_state == "reconciled":
        return "merged" if has_commit else "uncertain"
    if row_state == "closed":
        return "merged" if has_commit else "ended"
    if row_state == "consumed":
        return "uncertain" if event == "recovery" else "wait"
    if row_state == "may_be_sent":
        return "take_uncertain" if event == "recovery" else "wait"
    return "uncertain"


def window_settle_due(row: ModelPrLandingWindowRow | None, grant_number: int) -> bool:
    """Whether the row step's refusal of a window asks for a settlement of the earlier one.

    True only when row is not None, grant_number equals row.window_number + 1 (the next
    window: not the same number tried again and not a number further on) and row.state is
    uncertain, may_be_sent or consumed. Every other state asks nothing. It is asked only
    of the refusal the row step itself gave: a lost retire write or a lost open write
    asks nothing."""
    return (
        row is not None
        and grant_number == row.window_number + 1
        and row.state
        in (
            EnumPrLandingWindowState.UNCERTAIN,
            EnumPrLandingWindowState.MAY_BE_SENT,
            EnumPrLandingWindowState.CONSUMED,
        )
    )


def earlier_unsettled_reason(row: ModelPrLandingWindowRow | None) -> str:
    """The withheld reason when the row step refuses the next window as earlier_window_not_settled.

    When row is None or its state is not uncertain, may_be_sent or consumed (an open row
    with a dispatch), exactly "window_not_granted: earlier_window_not_settled", as today.
    Otherwise that text followed by " state=<state> pr=<pr_number> head=<head_sha>": the
    row's state word and its bound number and head in full, each "unknown" when the row
    has none. A person reads from it which change must be merged: the window of this
    repository stays closed until it is."""
    reason = "window_not_granted: earlier_window_not_settled"
    if row is None or row.state not in (
        EnumPrLandingWindowState.UNCERTAIN,
        EnumPrLandingWindowState.MAY_BE_SENT,
        EnumPrLandingWindowState.CONSUMED,
    ):
        return reason
    number = "unknown" if row.pr_number is None else str(row.pr_number)
    head = "unknown" if row.head_sha is None else row.head_sha
    return f"{reason} state={row.state.value} pr={number} head={head}"


def window_settle_request(
    asking: ModelPrLandingGithubRequest, row_number: int, row_version: int
) -> ModelPrLandingGithubRequest:
    """The one settle request sent beside the refusal.

    operation is settle_window. mode, repository, pr_number and head_sha are those of the
    refused arm request (the asking change's; the writing part reads nothing by them).
    window_number is row_number, the earlier row's; window_row_version is row_version,
    the version that row was read at. correlation_id is a new one, never the arm's: the
    workflow keeps no flight for this request and waits for no answer. No other optional
    field is set: no pr_node_id, dispatch_id, grant_revision, etag or goal_binding."""
    return ModelPrLandingGithubRequest.model_validate(
        {
            "correlation_id": uuid4(),
            "operation": EnumPrLandingGithubOperation.SETTLE_WINDOW,
            "mode": asking.mode,
            "repository": asking.repository,
            "pr_number": asking.pr_number,
            "head_sha": asking.head_sha,
            "window_number": row_number,
            "window_row_version": row_version,
        }
    )


def is_window_settle_answer(message: BaseModel) -> bool:
    """Whether a message is an answer to a settle request.

    True only for a GitHub completed or failed ingress message whose operation is
    settle_window. The writing part sends none; an older build's may still arrive. Such a
    message is dropped first in the leg, before any recovery of a membership: it changes
    nothing, settles nothing and sends nothing. An arm's answers are not one."""
    return (
        isinstance(
            message,
            ModelPrLandingGithubCompletedIngress | ModelPrLandingGithubFailedIngress,
        )
        and message.operation is EnumPrLandingGithubOperation.SETTLE_WINDOW
    )


def window_dispatch_id(key: str, window_number: int, head_sha: str) -> str:
    """The one dispatch of a head under a window; a grant's issuer can name it."""
    return f"{key}|window|{window_number}|{head_sha}"


def _keys(repository: str) -> tuple[str, str]:
    return (
        f"landing_window|row|{repository}",
        f"landing_window|dispatch|{repository}|",
    )


def _parsed_row(payload: str | None) -> ModelPrLandingWindowRow | None:
    if payload is None:
        return None
    try:
        return ModelPrLandingWindowRow.model_validate_json(payload)
    except ValidationError:
        return None


def _is_write(event: BaseModel) -> bool:
    """An emission that would change something on the source host."""
    if isinstance(event, ModelPrLandingGithubRequest):
        return (
            event.mode is EnumPrLandingGithubMode.ENFORCE
            and event.operation not in _READ_OPERATIONS
        )
    # The companion and conflict commands both carry dry_run.
    return getattr(event, "dry_run", None) is False


class HandlerPrLandingOrchestrator:
    """One leg per consumed message, under the row's compare-and-set."""

    def __init__(
        self,
        *,
        reducer: ProtocolPrLandingReducer | None = None,
        arm_gate: ProtocolPrLandingArmGate | None = None,
        classifier: ProtocolPrLandingHeadCheckClassifier | None = None,
        config: PrLandingOrchestratorConfig | None = None,
        store: ProtocolPrLandingRowStore | None = None,
        gate_facts: ProtocolPrLandingGateFacts | None = None,
        window_setting: WindowSettingReader = read_window_setting,
        window_store: WindowStoreSource = bind_window_store,
        goal_binding_switch: ProtocolPrLandingGoalBinding = (STORED_GOAL_BINDING),
    ) -> None:
        self._window_setting = window_setting
        self._window_store = window_store
        # OMN-20866: the contract's landing_config, not a code default, decides
        # each repository's mode; an explicit config is for tests only.
        self._config = config if config is not None else load_contract_config()
        gate = self._config.gate_facts
        if gate_facts is None and gate is not None:
            gate_facts = ProjectionGateFactsReader(gate)
        self._ports = PrLandingOrchestratorPorts(
            reducer=reducer if reducer is not None else bind_reducer(),
            arm_gate=arm_gate if arm_gate is not None else HandlerPrArmGate(),
            classifier=classifier
            if classifier is not None
            else TriageHeadCheckClassifier(),
            gate_facts=gate_facts,
            goal_binding=goal_binding_switch,
        )
        self._local_store: ProtocolPrLandingRowStore = (
            store if store is not None else bind_row_store()
        )

    @property
    def handler_type(self) -> Literal["NODE_HANDLER"]:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> Literal["ORCHESTRATOR"]:
        return "ORCHESTRATOR"

    def _store(self) -> ProtocolPrLandingRowStore:
        if read_active_state_io_rows() is not None:
            return shared_state_io_store()
        return self._local_store

    async def handle(self, request: PrLandingOrchestratorInput) -> list[BaseModel]:
        """Apply one message to its PR's landing row; return what to publish."""
        key = request.landing_key

        async def decide(
            row: ModelPrLandingWorkflowRow | None,
        ) -> tuple[ModelPrLandingWorkflowRow | None, PrLandingStepResult]:
            result = await self._window_leg(row, request)
            return result.row, result

        result = await run_with_cas_retry(self._store(), key, decide)
        if result.dropped_reason is not None:
            logger.info(
                "[PR-LANDING] %s %s dropped: %s",
                key,
                type(request).__name__,
                result.dropped_reason,
            )
        return list(result.emitted)

    # --- the one-target window (OMN-28609) -------------------------------------

    async def _window_leg(
        self,
        row: ModelPrLandingWorkflowRow | None,
        request: PrLandingOrchestratorInput,
    ) -> PrLandingStepResult:
        """One leg, with the window's own way in and its filter on what goes out."""
        if is_window_settle_answer(request):
            return PrLandingStepResult(
                row=None, dropped_reason="window: a settlement has no answer"
            )
        member = row.window if row is not None else None
        if row is not None and member is not None and member.outcome in _UNSETTLED:
            answer = (
                isinstance(
                    request,
                    ModelPrLandingGithubCompletedIngress
                    | ModelPrLandingGithubFailedIngress,
                )
                and request.correlation_id == member.correlation_id
                and request.head_sha == member.head_sha
                and request.operation is EnumPrLandingGithubOperation.ARM_AUTO_MERGE
            )
            if answer:
                not_mine = (
                    isinstance(request, ModelPrLandingGithubFailedIngress)
                    and request.detail == EnumPrLandingWindowRefusal.NOT_MINE.value
                )
                return await self._settle_window(
                    row,
                    member,
                    "not_mine" if not_mine else "answered",
                    request.detail
                    if isinstance(request, ModelPrLandingGithubFailedIngress)
                    else None,
                )
            if member.answered or row.effect_in_flight is None:
                # An answer came that could not be settled, or a stale recovery
                # cleared the flight: ask the window row.
                settled = await self._settle_window(
                    row,
                    member,
                    "recovery" if row.effect_in_flight is None else "answered",
                )
                if settled.row is not None:
                    after = await self._leg(settled.row, request)
                    return PrLandingStepResult(
                        row=after.row or settled.row,
                        emitted=(*settled.emitted, *after.emitted),
                    )
        return await self._leg(row, request)

    async def _leg(
        self,
        row: ModelPrLandingWorkflowRow | None,
        request: PrLandingOrchestratorInput,
    ) -> PrLandingStepResult:
        if row is not None and isinstance(request, ModelPrLandingGithubFailedIngress):
            flight = match_in_flight(row, request)
            reason = request.reason
            if reason is EnumPrLandingGithubFailureReason.WINDOW_NOT_THIS_CHANGE:
                # Only a window dispatch can hear this, and it is settled above.
                return PrLandingStepResult(
                    row=None, dropped_reason="not the window's arm"
                )
            if (
                reason is EnumPrLandingGithubFailureReason.WINDOW_REFUSED
                and flight is not None
                and is_product_arm(flight.intent)
                and not flight.recovery_uncertain
                and row.landing is not None
                and row.landing.head_sha == request.head_sha
            ):
                return await self._withheld(
                    row, row, f"window_not_granted: {request.detail}"
                )
        result = await run_leg(row, request, config=self._config, ports=self._ports)
        return await self._filter_writes(row, result)

    async def _withheld(
        self,
        original: ModelPrLandingWorkflowRow | None,
        row: ModelPrLandingWorkflowRow,
        reason: str,
        emitted: tuple[BaseModel, ...] = (),
    ) -> PrLandingStepResult:
        """Release the flight and take the arm back, its reason on the transition."""
        flight = row.effect_in_flight
        now = flight.sent_at if flight is not None else row.updated_at
        correlation = (
            flight.correlation_id
            if flight is not None
            else uuid5(PR_LANDING_NAMESPACE, f"{row.landing_key}|window|{reason}")
        )
        leg = _Leg(
            row.model_copy(update={"effect_in_flight": None}),
            now=now,
            config=self._config,
            ports=self._ports,
        )
        await _withhold_arm(leg, _MERGED_SOURCE, correlation, reason)
        if leg.row.pending_read:
            leg.dispatch()
        done = _finish(leg, original)
        return PrLandingStepResult(
            row=done.row, emitted=(*emitted, *done.emitted), dropped_reason=None
        )

    async def _filter_writes(
        self,
        original: ModelPrLandingWorkflowRow | None,
        result: PrLandingStepResult,
    ) -> PrLandingStepResult:
        """While the window is on, let out only the one write it names."""
        row = result.row
        if row is None or not any(_is_write(event) for event in result.emitted):
            return result
        member = row.window
        unsettled = member is not None and member.outcome in _UNSETTLED
        setting: ModelPrLandingWindowStoredSetting | None = None
        unreadable = False
        try:
            setting = await asyncio.to_thread(self._window_setting)
        except Exception:
            logger.exception("the landing_window setting cannot be read")
            unreadable = True
        if not unsettled and not unreadable and (setting is None or not setting.active):
            return result

        kept: list[BaseModel] = []
        withheld: str | None = None
        for event in result.emitted:
            if not _is_write(event):
                kept.append(event)
                continue
            flight = row.effect_in_flight
            is_flight = (
                flight is not None
                and isinstance(event, ModelPrLandingGithubRequest)
                and event.correlation_id == flight.correlation_id
            )
            if not is_flight:
                logger.info(
                    "[PR-LANDING] %s window on: %s not sent",
                    row.landing_key,
                    type(event).__name__,
                )
                continue
            assert flight is not None
            assert isinstance(event, ModelPrLandingGithubRequest)
            if not is_product_arm(flight.intent):
                row = row.model_copy(update={"effect_in_flight": None})
                logger.info(
                    "[PR-LANDING] %s window on: %s not sent",
                    row.landing_key,
                    event.operation.value,
                )
                continue
            if unsettled:
                withheld = "window_not_granted: dispatch_unsettled"
                continue
            if unreadable or setting is None:
                withheld = "window_not_granted: setting_unreadable"
                continue
            command, member, why, settle = await self._window_command(
                row, event, setting
            )
            if settle is not None:
                kept.append(settle)
            if command is None or member is None:
                withheld = why
                continue
            kept.append(command)
            row = row.model_copy(
                update={
                    "window": member,
                    "effect_in_flight": flight.model_copy(
                        update={
                            "intent": flight.intent.model_copy(
                                update={"kind": EnumPrLandingIntentKind.GITHUB_ARM}
                            )
                        }
                    ),
                }
            )
        if withheld is not None:
            return await self._withheld(original, row, withheld, tuple(kept))
        return PrLandingStepResult(row=row, emitted=tuple(kept))

    async def _window_command(
        self,
        row: ModelPrLandingWorkflowRow,
        request: ModelPrLandingGithubRequest,
        setting: ModelPrLandingWindowStoredSetting,
    ) -> tuple[
        ModelPrLandingGithubRequest | None,
        ModelPrLandingWindowMembership | None,
        str,
        ModelPrLandingGithubRequest | None,
    ]:
        """The window's merge command for this arm, or the named reason there is none."""
        grant = setting.grant
        head = request.head_sha
        tickets = row.observed_ticket_ids or ()
        refusal: EnumPrLandingWindowRefusal | None = None
        if grant is None:
            refusal = EnumPrLandingWindowRefusal.NO_GRANT
        elif (
            row.pr_node_id is None
            or head is None
            or row.base_ref is None
            or len(tickets) != 1
        ):
            refusal = EnumPrLandingWindowRefusal.ADMISSION_UNREAD
        else:
            refusal = grant_fit(
                grant,
                revision_read=setting.revision,
                revision_asked=setting.revision,
                window_number=grant.window_number,
                repository=row.repository,
                pr_number=row.pr_number,
                pr_node_id=row.pr_node_id,
                head_sha=head,
                base_ref=row.base_ref,
                ticket=tickets[0],
                method="SQUASH",
                now=datetime.now(UTC),
            )
        refused_on: list[tuple[ModelPrLandingWindowRow | None, int]] = []
        if refusal is None and grant is not None:
            try:
                refusal = self._open_window_row(
                    self._window_store(setting), row.repository, grant, refused_on
                )
            except Exception:
                logger.exception("the window store cannot be read or written")
                return None, None, "window_not_granted: store_unreadable", None
        if refusal in (
            EnumPrLandingWindowRefusal.MISMATCH_PR_NUMBER,
            EnumPrLandingWindowRefusal.MISMATCH_PR_NODE_ID,
            EnumPrLandingWindowRefusal.NOT_THE_WINDOWS_CHANGE,
        ):
            return None, None, f"window_not_this_change: {refusal.value}", None
        if refused_on and grant is not None:
            earlier, version = refused_on[0]
            settle = (
                window_settle_request(request, earlier.window_number, version)
                if earlier is not None
                and window_settle_due(earlier, grant.window_number)
                else None
            )
            return None, None, earlier_unsettled_reason(earlier), settle
        if refusal is not None or grant is None or head is None:
            why = refusal or EnumPrLandingWindowRefusal.ADMISSION_UNREAD
            return None, None, f"window_not_granted: {why.value}", None
        number = grant.window_number
        dispatch_id = window_dispatch_id(row.landing_key, number, head)
        command = ModelPrLandingGithubRequest.model_validate(
            {
                **request.model_dump(exclude_unset=True),
                "operation": EnumPrLandingGithubOperation.ARM_AUTO_MERGE,
                "merge_method": "SQUASH",
                "window_number": number,
                "dispatch_id": dispatch_id,
                "grant_revision": setting.revision,
            }
        )
        member = ModelPrLandingWindowMembership(
            window_number=number,
            dispatch_id=dispatch_id,
            correlation_id=command.correlation_id,
            head_sha=head,
            grant_revision=setting.revision,
        )
        return command, member, "", None

    def _open_window_row(
        self,
        store: ProtocolPrLandingWindowStore,
        repository: str,
        grant: ModelPrLandingWindowGrant,
        refused_on: list[tuple[ModelPrLandingWindowRow | None, int]],
    ) -> EnumPrLandingWindowRefusal | None:
        """Make the open row for the grant's number, or say why it may not be made.

        Three writes in this order: the earlier row ends, its copy is kept, the
        next number is opened. Each is conditional, so a lost one stops here and
        a later leg takes up where it was left.
        """
        window_key, _ = _keys(repository)
        stored = store.load(window_key)
        current = _parsed_row(stored.payload)
        step = window_row_step(stored.payload is not None, current, grant.window_number)
        if isinstance(step, EnumPrLandingWindowRefusal):
            # Only the row step's refusal asks; a lost write below does not.
            if step is EnumPrLandingWindowRefusal.EARLIER_NOT_SETTLED:
                refused_on.append((current, stored.version))
            return step
        if step is EnumPrLandingWindowRowStep.KEEP:
            assert current is not None
            if current.pr_node_id != grant.pr_node_id:
                return EnumPrLandingWindowRefusal.NOT_THE_WINDOWS_CHANGE
            return None
        version = stored.version
        if step is EnumPrLandingWindowRowStep.RETIRE:
            assert current is not None
            current = current.model_copy(
                update={"state": EnumPrLandingWindowState.CLOSED}
            )
            if not store.compare_and_set(
                window_key, version, version + 1, current.model_dump_json()
            ):
                return EnumPrLandingWindowRefusal.EARLIER_NOT_SETTLED
            version += 1
        if current is not None:
            kept_key = f"{window_key}|{current.window_number}"
            # The same copy already there is a retry; it is compared as parsed.
            if (
                not store.compare_and_set(kept_key, 0, 1, current.model_dump_json())
                and _parsed_row(store.load(kept_key).payload) != current
            ):
                return EnumPrLandingWindowRefusal.ARCHIVE_DIFFERS
        opened = ModelPrLandingWindowRow(
            window_number=grant.window_number,
            state=EnumPrLandingWindowState.OPEN,
            repository=repository,
            pr_node_id=grant.pr_node_id,
        )
        # Another lander may move the row first: its row serves only if it is this one.
        if (
            not store.compare_and_set(
                window_key, version, version + 1, opened.model_dump_json()
            )
            and _parsed_row(store.load(window_key).payload) != opened
        ):
            return EnumPrLandingWindowRefusal.EARLIER_NOT_SETTLED
        return None

    async def _settle_window(
        self,
        row: ModelPrLandingWorkflowRow,
        member: ModelPrLandingWindowMembership,
        event: str,
        detail: str | None = None,
    ) -> PrLandingStepResult:
        """Say how a window dispatch ended, from its record and the window row."""
        waiting = PrLandingStepResult(
            row=None, dropped_reason="window: not this dispatch's end"
        )
        # An answer consumed unread is remembered: no later message repeats it,
        # and a row that keeps being written is never released as stale.
        unread = waiting
        if event == "answered" and not member.answered:
            noted = member.model_copy(update={"answered": True})
            unread = PrLandingStepResult(row=row.model_copy(update={"window": noted}))
        try:
            setting = await asyncio.to_thread(self._window_setting)
            if setting is None:
                return unread
            action, reason, commit = self._window_action(
                self._window_store(setting), row, member, event
            )
        except Exception:
            logger.exception("the window store cannot be read or written")
            return unread
        if action == "wait":
            return waiting

        flight = row.effect_in_flight
        if flight is not None and flight.correlation_id != member.correlation_id:
            flight = None
        now = flight.sent_at if flight is not None else row.updated_at
        released = row.model_copy(
            update={"effect_in_flight": None} if flight is not None else {}
        )
        if action == "uncertain":
            if member.outcome == "uncertain" and flight is None:
                return waiting
            held = released.model_copy(
                update={"window": member.model_copy(update={"outcome": "uncertain"})}
            )
            return PrLandingStepResult(row=held)
        if action == "merged":
            settled = released.model_copy(
                update={
                    "window": member.model_copy(
                        update={"outcome": "merged", "merge_commit_sha": commit}
                    )
                }
            )
            leg = _Leg(settled, now=now, config=self._config, ports=self._ports)
            await leg.apply_and_evaluate(
                ModelPrLandingObservation(
                    repository=row.repository,
                    pr_number=row.pr_number,
                    landing_key=landing_key(row.repository, row.pr_number),
                    kind=EnumPrLandingObservationKind.MERGED,
                    observed_at=now,
                    source_topic=_MERGED_SOURCE,
                    source_event_id=member.dispatch_id,
                )
            )
            return _finish(leg, row)

        if flight is not None and flight.recovery_uncertain:
            # A refusal cannot settle an earlier uncertain write.
            return PrLandingStepResult(row=None, dropped_reason="not the current arm")
        outcome: Literal["refused", "unsent"] = (
            "refused" if action == "refused" else "unsent"
        )
        settled = released.model_copy(
            update={"window": member.model_copy(update={"outcome": outcome})}
        )
        mismatch = (reason or detail) in (
            EnumPrLandingWindowRefusal.NOT_THE_WINDOWS_CHANGE.value,
            EnumPrLandingWindowRefusal.BINDING_UNREADABLE.value,
        )
        landing = settled.landing
        if landing is None or landing.head_sha != member.head_sha:
            return PrLandingStepResult(row=settled)
        withheld = (
            EnumPrLandingWithheldReason.WINDOW_NOT_THIS_CHANGE
            if mismatch
            else EnumPrLandingWithheldReason.WINDOW_UNSENT
        )
        return await self._withheld(row, settled, withheld.value)

    def _window_action(
        self,
        store: ProtocolPrLandingWindowStore,
        row: ModelPrLandingWorkflowRow,
        member: ModelPrLandingWindowMembership,
        event: str,
    ) -> tuple[str, str | None, str | None]:
        """Read, and where the rule says so write, until the dispatch has one answer."""
        window_key, records = _keys(row.repository)
        record_key = f"{records}{member.window_number}"
        for _step in _SETTLE_STEPS:
            payload = store.load(record_key).payload
            record = json.loads(payload) if payload is not None else {}
            stored = store.load(window_key)
            window_row = _parsed_row(stored.payload)
            current = (
                window_row is not None
                and window_row.window_number == member.window_number
            )
            if window_row is not None and not current:
                # A later number holds the row: read this one's kept copy, never change it.
                window_row = _parsed_row(
                    store.load(f"{window_key}|{member.window_number}").payload
                )
            if record:
                same = record.get("dispatch_id") == member.dispatch_id and (
                    window_row is None or window_row.dispatch_id == member.dispatch_id
                )
            else:
                same = (
                    current
                    and window_row is not None
                    and window_row.pr_node_id == row.pr_node_id
                )
            commit = window_row.merge_commit_sha if window_row and same else None
            action = window_settlement(
                event,
                record.get("outcome"),
                window_row.state.value if window_row is not None else None,
                same,
                commit is not None,
            )
            if action not in ("claim", "take_uncertain"):
                return action, record.get("reason"), commit
            if window_row is None or not current:
                return "uncertain", None, None
            unsent = action != "take_uncertain"
            reason = (
                EnumPrLandingWindowRefusal.NOT_MINE
                if unsent
                else EnumPrLandingWindowRefusal.OUTCOME_UNCERTAIN
            ).value
            execution = uuid4().hex
            taken = window_row.model_copy(
                update={
                    "state": EnumPrLandingWindowState.UNSENT
                    if unsent
                    else EnumPrLandingWindowState.UNCERTAIN,
                    "execution_id": execution,
                    "dispatch_id": member.dispatch_id,
                    "reason": reason,
                }
            ).model_dump_json()
            # A lost write means the owner moved on: read again.
            if action == "claim":
                # The number and the row together, so a late command finds both taken.
                lost = json.dumps(
                    {
                        "outcome": "refused",
                        "execution_id": execution,
                        "dispatch_id": member.dispatch_id,
                        "head_sha": member.head_sha,
                        "reason": reason,
                    }
                )
                store.claim_open(record_key, lost, window_key, stored.version, taken)
            else:
                store.compare_and_set(
                    window_key, stored.version, stored.version + 1, taken
                )
        return "wait", None, None

    async def handle_async(
        self, request: PrLandingOrchestratorInput
    ) -> ModelHandlerOutput[None]:
        """Runtime entrypoint: the leg's emissions as publishable handler output.

        The compose runtime publishes ``events`` through the contract's
        ``published_events`` map and, for this ``state_io`` node, captures them
        into the row's outbox in the same compare-and-set (OMN-20127).
        """
        events = await self.handle(request)
        return ModelHandlerOutput.for_orchestrator(
            input_envelope_id=uuid4(),
            correlation_id=_correlation_of(request),
            handler_id="node_pr_landing_orchestrator.workflow",
            events=tuple(events),
        )


def _correlation_of(request: PrLandingOrchestratorInput) -> UUID:
    """The inbound correlation id, or one derived from the landing key."""
    candidate = getattr(request, "correlation_id", None)
    if isinstance(candidate, UUID):
        return candidate
    if isinstance(candidate, str):
        try:
            return UUID(candidate)
        except ValueError:
            pass
    return uuid5(PR_LANDING_NAMESPACE, f"{request.landing_key}|handler-output")


__all__: list[str] = ["HandlerPrLandingOrchestrator"]
