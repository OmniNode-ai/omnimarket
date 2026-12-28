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
its window names, and only while exactly one current grant matches the change;
every other arm is withheld with its reason and every other enforced write is
dropped. The row remembers that dispatch in a field no stale recovery clears, and
while it is unsettled no write for the change goes out. How it ended is read from
the window row and the dispatch record, never from the flight field. The base tip
is not judged here (this node reads no GitHub): the writing part reads the tip
and compares it with the grant before it sends.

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
from collections.abc import Callable, Sequence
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
from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayNotFoundError
from omnimarket.models.pr_landing_window.enum_pr_landing_window_refusal import (
    EnumPrLandingWindowRefusal,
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

_WINDOW_SETTING_ID = "landing_window"
_READ_OPERATIONS = frozenset(
    {
        EnumPrLandingGithubOperation.READ_HEAD_CHECKS,
        EnumPrLandingGithubOperation.READ_PR_STATE,
    }
)
_UNSETTLED = (None, "uncertain")
# One pass per write the settlement rule can ask for, then the last read.
_SETTLE_STEPS = ("claim", "take_unsent", "take_uncertain", "read")
_MERGED_SOURCE = "internal:pr-landing-window"

WindowSettingReader = Callable[[], ModelPrLandingWindowSetting | None]
WindowStoreSource = Callable[
    [ModelPrLandingWindowSetting], ProtocolPrLandingWindowStore
]


def read_window_setting() -> ModelPrLandingWindowSetting | None:
    """The stored ``landing_window``; None only when there is no such record."""
    try:
        return load_store_setting(_WINDOW_SETTING_ID, ModelPrLandingWindowSetting)
    except NodeOverlayNotFoundError:
        return None


# --- the two decisions of this half (pure) ----------------------------------


def window_issue_refusal(
    row: ModelPrLandingWindowRow | None,
    grants: Sequence[ModelPrLandingWindowGrant | None],
    repository: str,
    pr_number: int,
    pr_node_id: str | None,
    head_sha: str | None,
    base_ref: str | None,
    ticket: str | None,
    dispatch_id: str,
    now: datetime,
) -> EnumPrLandingWindowRefusal | None:
    """Return the first landing-window refusal, or None if issuance may proceed."""
    if row is None:
        return EnumPrLandingWindowRefusal.BINDING_UNREADABLE
    if pr_node_id is None or head_sha is None or base_ref is None or ticket is None:
        return EnumPrLandingWindowRefusal.ADMISSION_UNREAD
    if row.repository != repository or row.pr_node_id != pr_node_id:
        return EnumPrLandingWindowRefusal.NOT_THE_WINDOWS_CHANGE
    if row.state is not EnumPrLandingWindowState.OPEN:
        return EnumPrLandingWindowRefusal.WINDOW_NOT_OPEN
    if len(grants) == 0:
        return EnumPrLandingWindowRefusal.NO_GRANT
    if len(grants) > 1:
        return EnumPrLandingWindowRefusal.SECOND_GRANT
    grant = grants[0]
    if grant is None:
        return EnumPrLandingWindowRefusal.MALFORMED_GRANT
    if grant.issued_at > now:
        return EnumPrLandingWindowRefusal.FUTURE_GRANT
    if grant.expires_at <= now:
        return EnumPrLandingWindowRefusal.EXPIRED_GRANT
    if grant.window_number != row.window_number:
        return EnumPrLandingWindowRefusal.NO_GRANT
    if grant.repository != repository:
        return EnumPrLandingWindowRefusal.MISMATCH_REPOSITORY
    if grant.pr_number != pr_number:
        return EnumPrLandingWindowRefusal.MISMATCH_PR_NUMBER
    if grant.pr_node_id != pr_node_id:
        return EnumPrLandingWindowRefusal.MISMATCH_PR_NODE_ID
    if grant.head_sha != head_sha:
        return EnumPrLandingWindowRefusal.MISMATCH_HEAD_SHA
    if grant.base_ref != base_ref:
        return EnumPrLandingWindowRefusal.MISMATCH_BASE_REF
    if grant.ticket != ticket:
        return EnumPrLandingWindowRefusal.MISMATCH_TICKET
    if grant.dispatch_id != dispatch_id:
        return EnumPrLandingWindowRefusal.MISMATCH_DISPATCH_ID
    if grant.method != "SQUASH":
        return EnumPrLandingWindowRefusal.MISMATCH_METHOD
    return None


def window_settlement(
    event: str,
    record_outcome: str | None,
    row_state: str | None,
    same_dispatch: bool,
    has_commit: bool,
) -> str:
    """Settle a window event by ordered rules."""
    if event == "not_mine":
        return "wait"
    if record_outcome is None:
        return "claim"
    if record_outcome == "refused":
        return "refused"
    if not same_dispatch:
        return "uncertain"
    if row_state == "unsent":
        return "ended"
    if row_state == "reconciled":
        return "merged" if has_commit else "uncertain"
    if row_state == "closed":
        return "merged" if has_commit else "ended"
    if row_state == "consumed":
        return "take_unsent" if event == "recovery" else "wait"
    if row_state == "may_be_sent":
        return "take_uncertain" if event == "recovery" else "wait"
    return "uncertain"


def window_dispatch_id(key: str, window_number: int, head_sha: str) -> str:
    """The one dispatch of a head under a window; a grant's issuer can name it."""
    return f"{key}|window|{window_number}|{head_sha}"


def _keys(repository: str) -> tuple[str, str, str]:
    return (
        f"landing_window|row|{repository}",
        f"landing_window|grant|{repository}|",
        f"landing_window|dispatch|{repository}|",
    )


def _parsed_row(payload: str | None) -> ModelPrLandingWindowRow | None:
    if payload is None:
        return None
    try:
        return ModelPrLandingWindowRow.model_validate_json(payload)
    except ValidationError:
        return None


def _parsed_grant(payload: str) -> ModelPrLandingWindowGrant | None:
    try:
        return ModelPrLandingWindowGrant.model_validate_json(payload)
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
                    row, member, "not_mine" if not_mine else "answered"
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
        setting: ModelPrLandingWindowSetting | None = None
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
            command, member, why = await self._window_command(row, event, setting)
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
        setting: ModelPrLandingWindowSetting,
    ) -> tuple[
        ModelPrLandingGithubRequest | None,
        ModelPrLandingWindowMembership | None,
        str,
    ]:
        """The window's merge command for this arm, or the named reason there is none."""
        window_key, grants_prefix, _ = _keys(row.repository)
        try:
            store = self._window_store(setting)
            window_row = _parsed_row(store.load(window_key).payload)
            grants: tuple[ModelPrLandingWindowGrant | None, ...] = ()
            if window_row is not None:
                grants = tuple(
                    _parsed_grant(payload)
                    for payload in store.load_prefix(
                        f"{grants_prefix}{window_row.window_number}|"
                    )
                )
        except Exception:
            logger.exception("the window store cannot be read")
            return None, None, "window_not_granted: store_unreadable"
        number = window_row.window_number if window_row is not None else 0
        head = request.head_sha
        dispatch_id = window_dispatch_id(row.landing_key, number, head or "")
        tickets = row.observed_ticket_ids or ()
        refusal = window_issue_refusal(
            window_row,
            grants,
            row.repository,
            row.pr_number,
            row.pr_node_id,
            head,
            row.base_ref,
            tickets[0] if len(tickets) == 1 else None,
            dispatch_id,
            datetime.now(UTC),
        )
        if refusal is EnumPrLandingWindowRefusal.NOT_THE_WINDOWS_CHANGE:
            return None, None, f"window_not_this_change: {refusal.value}"
        if refusal is not None or head is None:
            why = refusal or EnumPrLandingWindowRefusal.ADMISSION_UNREAD
            return None, None, f"window_not_granted: {why.value}"
        command = ModelPrLandingGithubRequest.model_validate(
            {
                **request.model_dump(exclude_unset=True),
                "operation": EnumPrLandingGithubOperation.ARM_AUTO_MERGE,
                "merge_method": "SQUASH",
                "window_number": number,
                "dispatch_id": dispatch_id,
            }
        )
        member = ModelPrLandingWindowMembership(
            window_number=number,
            dispatch_id=dispatch_id,
            correlation_id=command.correlation_id,
            head_sha=head,
        )
        return command, member, ""

    async def _settle_window(
        self,
        row: ModelPrLandingWorkflowRow,
        member: ModelPrLandingWindowMembership,
        event: str,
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
                self._window_store(setting), row.repository, member, event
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
        mismatch = reason in (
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
        repository: str,
        member: ModelPrLandingWindowMembership,
        event: str,
    ) -> tuple[str, str | None, str | None]:
        """Read, and where the rule says so write, until the dispatch has one answer."""
        window_key, _, records = _keys(repository)
        record_key = f"{records}{member.window_number}|{member.dispatch_id}"
        for _step in _SETTLE_STEPS:
            payload = store.load(record_key).payload
            record = json.loads(payload) if payload is not None else {}
            stored = store.load(window_key)
            window_row = _parsed_row(stored.payload)
            same = (
                window_row is not None
                and window_row.window_number == member.window_number
                and window_row.dispatch_id == member.dispatch_id
            )
            commit = window_row.merge_commit_sha if window_row and same else None
            action = window_settlement(
                event,
                record.get("outcome"),
                window_row.state.value if window_row is not None else None,
                same,
                commit is not None,
            )
            if action == "claim":
                # Own the dispatch first, so that a late command finds it taken.
                lost = json.dumps(
                    {
                        "outcome": "refused",
                        "execution_id": uuid4().hex,
                        "reason": EnumPrLandingWindowRefusal.NOT_MINE.value,
                    }
                )
                store.first_act(
                    record_key, lost, lost, window_key, stored.version, None
                )
                continue
            if action in ("take_unsent", "take_uncertain"):
                assert window_row is not None
                unsent = action == "take_unsent"
                taken = window_row.model_copy(
                    update={
                        "state": EnumPrLandingWindowState.UNSENT
                        if unsent
                        else EnumPrLandingWindowState.UNCERTAIN,
                        "execution_id": uuid4().hex,
                        "reason": EnumPrLandingWindowRefusal.NOT_MINE.value
                        if unsent
                        else EnumPrLandingWindowRefusal.OUTCOME_UNCERTAIN.value,
                    }
                )
                # A lost write means the owner moved on: read again.
                store.compare_and_set(
                    window_key,
                    stored.version,
                    stored.version + 1,
                    taken.model_dump_json(),
                )
                continue
            return action, record.get("reason"), commit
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
