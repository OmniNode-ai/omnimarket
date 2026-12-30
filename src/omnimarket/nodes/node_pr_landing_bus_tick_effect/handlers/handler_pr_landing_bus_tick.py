# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One landing tick served from a bus request by the host that takes its lease (OMN-19998).

handle(ModelLandingBusTickRequest) -> ModelLandingBusTickResult, on every host that reads the request:

1. Take the tick's lease through node_lease_receipt_reducer, whose table is a fold over the lease
   topic (lease_log_store). A live lease of another run leaves the request to its holder: this host
   publishes nothing. A lease past its deadline is released and taken, so a tick whose host died is
   served by the next host that reads the request.
2. Read the newest facts record of the landing snapshot step inside the overlay's age bound.
3. Read the controller state: the state record with the highest lease epoch on the state topic, or
   the state the facts record carries when the topic holds none yet. Facts the state on the bus is
   already past are not decided a second time (facts_already_decided).
4. Decide through the landing decision node.
5. Write the next state under the lease epoch, then publish the completed event with the decision's
   actions. A holder past its own deadline, or one a higher epoch has replaced, writes nothing and
   ends in the typed failed event state_fenced.

The handler reads and writes no file: a host needs the overlay, its name and the bus. This slice
never constructs a merge, arm or rerun writer. Between the decision and the state record it hands the
planned steps of an accepted draft to the hands serve() is given, when there are any (OMN-27838).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol
from uuid import uuid4

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

from omnimarket.models.landing_bus_tick import (
    EnumBusTickFailureReason,
    EnumBusTickStateSource,
    EnumBusTickStatus,
    ModelLandingBusTickAction,
    ModelLandingBusTickCompletedEvent,
    ModelLandingBusTickFailedEvent,
    ModelLandingBusTickRequest,
    ModelLandingBusTickResult,
    ModelLandingTickStateRecord,
)
from omnimarket.models.landing_decision import (
    EnumLandingDraftStep,
    ModelLandingControllerState,
    ModelLandingDraftStep,
    ModelLandingFacts,
)
from omnimarket.models.landing_tick_record import ModelLandingTickRecord
from omnimarket.models.lease_receipt.enum_lease import (
    EnumLeaseOperation,
    EnumLeaseReason,
    EnumLeaseStatus,
)
from omnimarket.models.lease_receipt.model_lease_overlay import ModelLeaseOverlay
from omnimarket.models.lease_receipt.model_lease_reduce import (
    ModelLeaseCaller,
    ModelLeaseReduceInput,
    ModelLeaseReduceOutput,
)
from omnimarket.models.lease_receipt.model_lease_table import ModelLeaseTable
from omnimarket.nodes.node_lease_receipt_reducer.handlers.handler_lease_receipt_reducer import (
    HandlerLeaseReceiptReducer,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.handlers.lease_log_store import (
    LogLeaseTableStore,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.handlers.topic_log import (
    InMemoryTopicLog,
    ProtocolTopicLog,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.models.model_bus_tick_overlay import (
    ModelBusTickOverlay,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.models.model_draft_steps import (
    ModelDraftStepsRequest,
    ModelDraftStepsResult,
)
from omnimarket.nodes.node_pr_landing_tick_orchestrator.handlers.tick_ports import (
    NodePathDecider,
    ProtocolTickDecider,
)

CONTRACT_PATH = Path(__file__).resolve().parents[1] / "contract.yaml"
_EXAMPLE_OVERLAY = Path(__file__).resolve().parents[1] / "bus_tick.overlay.example.yaml"
MODE = "observe"


def draft_step_key(step: ModelLandingDraftStep) -> str:
    """One planned step of one head, as the tick state records it once a node took it (OMN-27838)."""
    return f"{step.pr.partition('/')[2]}@{step.head_sha}:{step.step.value}"


class ProtocolDraftStepHands(Protocol):
    """Hands an accepted draft's planned steps to the nodes that act on them; never a ready mark or a merge.

    Called on every served tick, with no step too: the lab prover reaps its finished runs there.
    """

    def handle(self, request: ModelDraftStepsRequest) -> ModelDraftStepsResult: ...


class ModelBusTickTopics(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    request: str
    completed: str
    failed: str
    state: str
    lease: str
    facts: str


def bus_tick_topics() -> ModelBusTickTopics:
    """The tick's topics, as the contract's bus_tick section declares them."""
    contract = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    section = contract["bus_tick"]
    return ModelBusTickTopics(
        request=section["request_topic"],
        completed=section["completed_topic"],
        failed=section["failed_topic"],
        state=section["state_topic"],
        lease=section["lease_topic"],
        facts=section["facts_topic"],
    )


def default_overlay() -> ModelBusTickOverlay:
    """The node's shipped example overlay: the in-memory default when none is injected."""
    return ModelBusTickOverlay.model_validate(
        yaml.safe_load(_EXAMPLE_OVERLAY.read_text(encoding="utf-8"))
    )


def newest_state(
    values: tuple[bytes, ...], scope: str
) -> ModelLandingTickStateRecord | None:
    """The scope's state: the record with the highest lease epoch, the first one written under it.

    A holder whose lease was replaced writes under a lower epoch than the tick that replaced it, so its
    record is never the state, wherever in the log it lands.
    """
    newest: ModelLandingTickStateRecord | None = None
    for value in values:
        try:
            record = ModelLandingTickStateRecord.model_validate_json(value)
        except ValidationError:
            continue
        if record.scope == scope and (newest is None or record.epoch > newest.epoch):
            newest = record
    return newest


def _hands_own(step: ModelLandingDraftStep) -> bool:
    """Whether a node takes this step. A behind join is the decision's own branch update, not the hands'."""
    return step.step is not EnumLandingDraftStep.JOIN_BASE or step.base_conflict


def _replan(
    state: ModelLandingControllerState, not_taken: set[str]
) -> ModelLandingControllerState:
    """The state with no planned draft step on a pull request whose step no node took, so it is planned again."""
    if not not_taken:
        return state
    cleared = {"draft_step": None, "draft_step_head": None, "draft_step_at": None}
    return state.model_copy(
        update={
            "records": tuple(
                record.model_copy(update=cleared) if record.pr in not_taken else record
                for record in state.records
            )
        }
    )


def _still_open(
    keys: Sequence[str],
    facts: ModelLandingFacts,
    state: ModelLandingControllerState,
) -> tuple[str, ...]:
    """The taken steps of a pull request these facts show at that head, or the decision still keeps a record of.

    One facts record that leaves a pull request out keeps its entries, so a partial read cannot hand a step twice.
    """
    heads = {p.pr.partition("/")[2]: p.head_sha for p in facts.prs}
    known = {r.pr.partition("/")[2] for r in state.records}
    kept: list[str] = []
    for key in dict.fromkeys(keys):
        short, _, rest = key.partition("@")
        head = rest.partition(":")[0]
        if heads[short] == head if short in heads else short in known:
            kept.append(key)
    return tuple(kept)


class _Lease(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    epoch: int
    deadline_at: datetime


class HandlerPrLandingBusTick:
    """One host's side of the bus tick: take the lease, decide from the bus, record on the bus."""

    def __init__(
        self,
        *,
        overlay: ModelBusTickOverlay | None = None,
        host: str = "local",
        log: ProtocolTopicLog | None = None,
        decider: ProtocolTickDecider | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._overlay = overlay if overlay is not None else default_overlay()
        self._host = host
        self._log: ProtocolTopicLog = log if log is not None else InMemoryTopicLog()
        self._decider: ProtocolTickDecider = decider or NodePathDecider()
        self._clock: Callable[[], datetime] = clock or (lambda: datetime.now(UTC))
        self._topics = bus_tick_topics()
        self._subject = f"{self._overlay.lease.kind}:{self._overlay.scope}"

    # ------------------------------------------------------------------ the pass line
    @staticmethod
    def tick_line(result: ModelLandingBusTickResult) -> dict[str, object]:
        """The line a unit pass prints for one tick."""
        line: dict[str, object] = {
            "correlation_id": str(result.correlation_id),
            "status": result.status.value,
        }
        for name in ("epoch", "sequence", "held_by_run", "lease_reason"):
            value = getattr(result, name)
            if value is not None:
                line[name] = value
        if result.failure_reason is not None:
            line["failure_reason"] = result.failure_reason.value
            line["failure_detail"] = result.failure_detail
        if result.state_source is not None:
            line["state_source"] = result.state_source.value
        if result.status is EnumBusTickStatus.COMPLETED:
            line["actions"] = len(result.actions)
        if result.draft_steps_taken:
            line["draft_steps_taken"] = list(result.draft_steps_taken)
        if result.draft_steps_failure:
            line["draft_steps_failure"] = result.draft_steps_failure
        return line

    # ------------------------------------------------------------------ requests
    def request(self, requested_by: str) -> ModelLandingBusTickRequest:
        """Publish one request for a tick of this overlay's scope."""
        request = ModelLandingBusTickRequest(
            correlation_id=uuid4(),
            scope=self._overlay.scope,
            requested_at=self._clock(),
            requested_by=requested_by,
        )
        self._append(self._topics.request, request)
        return request

    def unanswered(self) -> tuple[ModelLandingBusTickRequest, ...]:
        """This scope's requests inside the age bound that no host completed or failed, oldest first."""
        overlay = self._overlay
        answered: set[str] = set()
        for topic in (self._topics.completed, self._topics.failed):
            for record in self._log.tail(topic, overlay.request_tail_records).keyed(
                overlay.scope
            ):
                try:
                    answered.add(str(json.loads(record.value)["correlation_id"]))
                except (ValueError, KeyError, TypeError):
                    continue
        oldest = self._clock() - timedelta(seconds=overlay.request_max_age_seconds)
        open_requests: list[ModelLandingBusTickRequest] = []
        for record in self._log.tail(
            self._topics.request, overlay.request_tail_records
        ).keyed(overlay.scope):
            try:
                request = ModelLandingBusTickRequest.model_validate_json(record.value)
            except ValidationError:
                continue
            # the broker's stamp bounds the age: a request cannot make itself young
            if record.timestamp < oldest or request.scope != overlay.scope:
                continue
            if str(request.correlation_id) not in answered:
                open_requests.append(request)
        return tuple(open_requests)

    # ------------------------------------------------------------------ the tick
    def handle(self, request: ModelLandingBusTickRequest) -> ModelLandingBusTickResult:
        """One tick that hands no draft step over."""
        return self.serve(request, hands=None)

    def serve(
        self,
        request: ModelLandingBusTickRequest,
        *,
        hands: ProtocolDraftStepHands | None,
    ) -> ModelLandingBusTickResult:
        """One tick; a served one hands an accepted draft's planned steps to ``hands``."""
        overlay = self._overlay
        if request.scope != overlay.scope:
            raise ValueError(
                f"the request is for scope {request.scope}; this host serves {overlay.scope}"
            )
        run = f"{self._host}:{request.correlation_id}"
        taken = self._take_lease(run)
        if isinstance(taken, ModelLandingBusTickResult):
            return taken.model_copy(update={"correlation_id": request.correlation_id})
        lease = taken

        record, problem = self._facts()
        if record is None:
            return self._failed(request, run, lease, *problem)
        projected = self._state()
        source = (
            EnumBusTickStateSource.PROJECTION
            if projected is not None
            else EnumBusTickStateSource.CARRIED
        )
        facts = self._scoped(record.facts)
        if projected is not None:
            if record.facts.tick <= projected.state.last_tick:
                return self._failed(
                    request,
                    run,
                    lease,
                    EnumBusTickFailureReason.FACTS_ALREADY_DECIDED,
                    f"the newest facts are tick {record.facts.tick}; the state on the bus "
                    f"is at tick {projected.state.last_tick}",
                )
            facts = facts.model_copy(update={"state": projected.state})
        try:
            decision = self._decider.decide(facts, overlay.fair_share)
        except Exception as exc:
            return self._failed(
                request,
                run,
                lease,
                EnumBusTickFailureReason.DECISION_RAISED,
                type(exc).__name__,
            )
        actions = tuple(
            ModelLandingBusTickAction(kind=action.kind, subject=action.subject)
            for action in decision.actions
        )

        now = self._clock()
        state = ModelLandingTickStateRecord(
            scope=overlay.scope,
            sequence=(projected.sequence if projected is not None else 0) + 1,
            epoch=lease.epoch,
            holder_run=run,
            host=self._host,
            recorded_at=now,
            request_correlation_id=request.correlation_id,
            facts_correlation_id=record.correlation_id,
            state=decision.next_state,
            draft_taken=projected.draft_taken if projected is not None else (),
        )
        payload = state.model_dump_json().encode("utf-8")
        if len(payload) > overlay.state_max_bytes:
            return self._failed(
                request,
                run,
                lease,
                EnumBusTickFailureReason.STATE_TOO_LARGE,
                f"{len(payload)} bytes, bound {overlay.state_max_bytes}",
            )
        if now >= lease.deadline_at:
            return self._failed(
                request,
                run,
                lease,
                EnumBusTickFailureReason.STATE_FENCED,
                "the tick ran past its lease deadline; its state is not written",
            )
        handed = ModelDraftStepsResult()
        hand_failure = ""
        fresh = tuple(
            s
            for s in decision.draft_steps
            if draft_step_key(s) not in state.draft_taken
        )
        settings = overlay.draft_steps
        if hands is not None and settings is not None:
            try:
                handed = hands.handle(
                    ModelDraftStepsRequest(
                        steps=fresh,
                        facts=facts,
                        now=now,
                        lab_repos=settings.lab_repos,
                        ledger_path=settings.ledger_path,
                    )
                )
            except (
                Exception
            ) as exc:  # nothing counts as taken; the tick is still recorded
                hand_failure = f"{type(exc).__name__}: {exc}"[:400]
        taken_keys = tuple(draft_step_key(s) for s in handed.taken)
        state = state.model_copy(
            update={
                # a step no node took is not running: it is planned again, by this host or one that has hands
                "state": _replan(
                    decision.next_state,
                    {s.pr for s in fresh if _hands_own(s) and s not in handed.taken},
                ),
                "draft_taken": _still_open(
                    (*state.draft_taken, *taken_keys), facts, decision.next_state
                ),
            }
        )
        payload = state.model_dump_json().encode("utf-8")
        self._log.append(self._topics.state, overlay.scope, payload)
        written = self._state()
        if written is None or written.holder_run != run:
            return self._failed(
                request,
                run,
                lease,
                EnumBusTickFailureReason.STATE_FENCED,
                "a later lease epoch already recorded the state",
            )
        self._append(
            self._topics.completed,
            ModelLandingBusTickCompletedEvent(
                correlation_id=request.correlation_id,
                scope=overlay.scope,
                host=self._host,
                holder_run=run,
                epoch=lease.epoch,
                sequence=state.sequence,
                mode=MODE,
                facts_tick=record.facts.tick,
                facts_correlation_id=record.correlation_id,
                facts_observed_at=record.facts.observed_at,
                state_source=source,
                state_sequence_read=(
                    projected.sequence if projected is not None else None
                ),
                actions=actions,
                writes_performed=handed.pushes,
                draft_steps_taken=taken_keys,
                draft_steps_failure=hand_failure,
                completed_at=self._clock(),
            ),
        )
        return ModelLandingBusTickResult(
            correlation_id=request.correlation_id,
            scope=overlay.scope,
            host=self._host,
            status=EnumBusTickStatus.COMPLETED,
            epoch=lease.epoch,
            sequence=state.sequence,
            state_source=source,
            actions=actions,
            draft_steps_taken=taken_keys,
            draft_steps_failure=hand_failure,
        )

    # ------------------------------------------------------------------ the lease
    def _take_lease(self, run: str) -> _Lease | ModelLandingBusTickResult:
        """The lease of this scope's tick for ``run``, or the result that says why this host has none."""
        settings = self._overlay.lease
        store = LogLeaseTableStore(
            self._log,
            topic=self._topics.lease,
            key=self._overlay.scope,
            writer=run,
            tail_records=settings.tail_records,
        )
        reducer = HandlerLeaseReceiptReducer(
            ModelLeaseOverlay(lease_kinds={settings.kind: settings.config}),
            store=store,
            clock=self._clock,
        )
        now = self._clock()
        table = store.read(settings.kind)
        if table is None:
            # no lease table on the bus (the first tick, or the lease topic's retention passed): the
            # first epoch granted is above every epoch a state record was written under, so the state
            # chain never sees an epoch twice
            recorded = self._state()
            table = ModelLeaseTable(
                kind=settings.kind,
                next_epoch=1 if recorded is None else recorded.epoch + 1,
            )
        live = next(
            (lease for lease in table.leases if lease.subject == self._subject), None
        )
        if live is not None:
            if now < live.deadline_at:
                return self._no_lease(
                    EnumBusTickStatus.LEASE_HELD, EnumLeaseReason.HELD, live.holder_run
                )
            released = reducer.handle(
                self._command(EnumLeaseOperation.RELEASE, table, now, epoch=live.epoch)
            )
            if released.status is not EnumLeaseStatus.RECORDED:
                return self._refused(released)
            table = released.table
        acquired = reducer.handle(
            self._command(
                EnumLeaseOperation.ACQUIRE,
                table,
                now,
                holder_run=run,
                deadline_at=now + timedelta(seconds=settings.ttl_seconds),
            )
        )
        if acquired.status is not EnumLeaseStatus.RECORDED or acquired.epoch is None:
            return self._refused(acquired)
        return _Lease(
            epoch=acquired.epoch,
            deadline_at=now + timedelta(seconds=settings.ttl_seconds),
        )

    def _command(
        self,
        operation: EnumLeaseOperation,
        table: ModelLeaseTable,
        now: datetime,
        *,
        holder_run: str | None = None,
        epoch: int | None = None,
        deadline_at: datetime | None = None,
    ) -> ModelLeaseReduceInput:
        return ModelLeaseReduceInput(
            correlation_id=uuid4().hex,
            caller=ModelLeaseCaller(
                principal=self._overlay.lease.caller, channel="bus"
            ),
            operation=operation,
            table=table,
            subject=self._subject,
            now=now,
            holder_run=holder_run,
            epoch=epoch,
            deadline_at=deadline_at,
        )

    def _refused(self, reply: ModelLeaseReduceOutput) -> ModelLandingBusTickResult:
        held = reply.reason is EnumLeaseReason.HELD
        return self._no_lease(
            EnumBusTickStatus.LEASE_HELD if held else EnumBusTickStatus.LEASE_REFUSED,
            reply.reason,
            reply.held_by_run,
        )

    def _no_lease(
        self, status: EnumBusTickStatus, reason: EnumLeaseReason, held_by: str | None
    ) -> ModelLandingBusTickResult:
        return ModelLandingBusTickResult(
            correlation_id=uuid4(),  # replaced by handle with the request's own
            scope=self._overlay.scope,
            host=self._host,
            status=status,
            held_by_run=held_by,
            lease_reason=reason.value,
        )

    # ------------------------------------------------------------------ facts
    def _facts(
        self,
    ) -> tuple[ModelLandingTickRecord | None, tuple[EnumBusTickFailureReason, str]]:
        """The newest facts record inside the age bound, or why there is none."""
        overlay = self._overlay
        newest: ModelLandingTickRecord | None = None
        for entry in self._log.tail(
            self._topics.facts, overlay.facts_tail_records
        ).records:
            try:
                record = ModelLandingTickRecord.model_validate_json(entry.value)
            except ValidationError:
                continue  # the topic is shared: a record this node cannot read is not its facts
            if (
                overlay.facts_provenance is not None
                and overlay.facts_provenance not in record.provenance
            ):
                continue
            if newest is None or record.facts.observed_at > newest.facts.observed_at:
                newest = record
        if newest is None:
            return None, (
                EnumBusTickFailureReason.FACTS_MISSING,
                f"no facts record on {self._topics.facts}",
            )
        age = (self._clock() - newest.facts.observed_at).total_seconds()
        if age > overlay.facts_max_age_seconds:
            return None, (
                EnumBusTickFailureReason.FACTS_STALE,
                f"the newest facts are {int(age)} s old, bound {overlay.facts_max_age_seconds} s",
            )
        return newest, (EnumBusTickFailureReason.FACTS_MISSING, "")

    def _state(self) -> ModelLandingTickStateRecord | None:
        overlay = self._overlay
        tail = self._log.tail(self._topics.state, overlay.state_tail_records)
        return newest_state(
            tuple(entry.value for entry in tail.keyed(overlay.scope)), overlay.scope
        )

    def _scoped(self, facts: ModelLandingFacts) -> ModelLandingFacts:
        """The facts with only this scope's pull requests: the tick decides its scope and no other."""
        scope = self._overlay.scope
        return facts.model_copy(
            update={
                "prs": tuple(pr for pr in facts.prs if pr.pr.partition("#")[0] == scope)
            }
        )

    # ------------------------------------------------------------------ records
    def _append(self, topic: str, event: BaseModel) -> None:
        self._log.append(
            topic, self._overlay.scope, event.model_dump_json().encode("utf-8")
        )

    def _failed(
        self,
        request: ModelLandingBusTickRequest,
        run: str,
        lease: _Lease,
        reason: EnumBusTickFailureReason,
        detail: str,
    ) -> ModelLandingBusTickResult:
        self._append(
            self._topics.failed,
            ModelLandingBusTickFailedEvent(
                correlation_id=request.correlation_id,
                scope=self._overlay.scope,
                host=self._host,
                holder_run=run,
                epoch=lease.epoch,
                reason=reason,
                detail=detail[:400],
                failed_at=self._clock(),
            ),
        )
        return ModelLandingBusTickResult(
            correlation_id=request.correlation_id,
            scope=self._overlay.scope,
            host=self._host,
            status=EnumBusTickStatus.FAILED,
            epoch=lease.epoch,
            failure_reason=reason,
            failure_detail=detail[:400],
        )


__all__: list[str] = [
    "HandlerPrLandingBusTick",
    "ModelBusTickTopics",
    "ProtocolDraftStepHands",
    "bus_tick_topics",
    "default_overlay",
    "newest_state",
]
