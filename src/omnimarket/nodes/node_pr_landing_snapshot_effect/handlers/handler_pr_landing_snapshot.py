# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing snapshot step of the composed landing workflow (OMN-23409, rebuild piece 9).

One tick: read the tick's facts from the declared facts source, read each PR's GraphQL node id and
the head's failed run ids from the declared write-facts source in one batched read, fill them into
the PR facts the act-mode writer reads (pr_node_id, failed_run_ids), and record the filled facts of
the tick, appended to the recorder and published on the overlay's record topic. A write fact read
at another head than the facts' fills nothing. A tick that is unread, mismatched or already
recorded ends in the typed failed event and replaces no earlier record. With a controller source,
a controller tick is recorded once, however many passes read it (OMN-23757).

The record is published first and journaled only once the broker accepted it: a publish that
fails ends in the typed failed event publish_failed and leaves no journal row, so the next pass
takes the tick again (the journal grew 5.7 MB a tick on 2026-11-11 while every publish failed).
A record over the overlay's record_max_bytes is never offered to the broker: it ends in the
typed failed event record_too_large. The record carries the controller's decision rows only,
never its facts; the controller state carried onto the record's own facts keeps only the
pull-request records of the pull requests in the tick's facts.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from uuid import UUID

import yaml

from omnimarket.models.landing_controller_carry import (
    ModelLandingControllerCarry,
    decisions_of,
)
from omnimarket.models.landing_decision import (
    EnumLandingPrState,
    EnumLandingSuspension,
    EnumLivenessRead,
    ModelLandingControllerState,
    ModelLandingExternalJudged,
    ModelLandingFacts,
    ModelLandingLivenessFacts,
    ModelLandingPrFacts,
)
from omnimarket.nodes.node_pr_landing_decision_compute.adapters.merged_tree_check import (
    MergedTreeReader,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.handlers.snapshot_errors import (
    ControllerStateStaleError,
    ControllerTickOpenError,
    SnapshotSourceError,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.handlers.snapshot_ports import (
    InMemoryLandingFactsSource,
    InMemoryLandingSnapshotPublisher,
    InMemoryLandingTickRecorder,
    InMemoryLandingWriteFactsSource,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.models.model_landing_snapshot import (
    EnumSnapshotFailureReason,
    EnumSnapshotStatus,
    ModelLandingSnapshotFailedEvent,
    ModelLandingSnapshotRequest,
    ModelLandingSnapshotResult,
    ModelLandingTickRecord,
    ModelPrWriteFacts,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.models.model_snapshot_overlay import (
    ModelSnapshotOverlay,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.protocols.protocol_landing_snapshot import (
    ProtocolLandingControllerSource,
    ProtocolLandingFactsSource,
    ProtocolLandingSnapshotPublisher,
    ProtocolLandingTickRecorder,
    ProtocolLandingWriteFactsSource,
)

_OVERLAY_PATH = Path(__file__).resolve().parents[1] / "snapshot.overlay.example.yaml"


def default_overlay() -> ModelSnapshotOverlay:
    """The node's shipped example overlay: the in-memory default when none is injected."""
    return ModelSnapshotOverlay.model_validate(
        yaml.safe_load(_OVERLAY_PATH.read_text(encoding="utf-8"))
    )


def fill_write_facts(
    facts: ModelLandingFacts, write: dict[str, ModelPrWriteFacts]
) -> tuple[ModelLandingFacts, int, int]:
    """The facts with each PR's node id and failed run ids filled; and how many of each were filled."""
    node_ids = 0
    run_ids = 0
    prs: list[ModelLandingPrFacts] = []
    for pr in facts.prs:
        read = write.get(pr.pr)
        if read is None or read.head_sha != pr.head_sha:
            prs.append(pr)
            continue
        update: dict[str, object] = {"failed_run_ids": read.failed_run_ids}
        if read.pr_node_id is not None:
            update["pr_node_id"] = read.pr_node_id
            node_ids += 1
        if read.failed_run_ids:
            run_ids += 1
        prs.append(pr.model_copy(update=update))
    return facts.model_copy(update={"prs": tuple(prs)}), node_ids, run_ids


# What the PR watcher's state cannot give and the old controller's facts carry (OMN-23665): the
# controller's leases, records, worker results and blocker references (state, probes, results ...),
# and per pull request the classification, gates, parents and refs it read from the ledger and GitHub.
CARRIED_FACT_FIELDS: tuple[str, ...] = (
    "policy",
    "state",
    "probes",
    "results",
    "rebuild_acks",
    "producer_failures",
    "producer_release",
    "drain_requested",
    "load1",
    "available_engines",
    "fixer_hold",
    "fixer_hold_released_prs",
    "floor_breached_repos",
    "cause_owners",
    "cross_repo_causes",
    "cause_releases",
    "cause_escalations",
    "base_red_checks",
    "base_required_checks",
    "base_green_checks",
    "base_heads",
    "update_no_new_commits",
    "shared_check_verdicts",
)
CARRIED_PR_FIELDS: tuple[str, ...] = (
    "red_class",
    "red_annotations",
    "lab_check",
    "liveness",
    "ref_updates",
    "rerun_runs",
    "auto_merge_head",
    "gate_since",
    "gate_reasons",
    "suspensions",
    "runtime",
    "process_fix",
    "shared_red_cause",
    "priority_class",
    "lacks_base_head",
)


def _bounded_state(
    state: ModelLandingControllerState, held: set[str]
) -> ModelLandingControllerState:
    """The controller's state with the pull-request records of pull requests the tick does not hold dropped.

    A record of a pull request that is not in the tick's facts cannot change this tick's decision, and
    the records of every pull request the controller ever saw are most of its state's size.
    """
    return state.model_copy(
        update={"records": tuple(r for r in state.records if r.pr in held)}
    )


def carry_controller_state(
    facts: ModelLandingFacts,
    carry: ModelLandingControllerCarry,
    overlay: ModelSnapshotOverlay | None = None,
) -> ModelLandingFacts:
    """The facts with the controller's state carried onto them (OMN-23665).

    Every CARRIED_FACT_FIELDS value is the controller's. A pull request that is in the controller's
    facts at the same head takes the controller's CARRIED_PR_FIELDS values; one the controller does
    not hold, or holds at another head, keeps its own. The node's own prs, tick and observed_at stay.
    The external blockers the controller's sidecar holds as judged are filled onto the matching pull
    requests, and the overlay's external blocker values onto the policy (OMN-22921).
    """
    held = {pr.pr: pr for pr in carry.facts.prs}
    judged: dict[str, list[ModelLandingExternalJudged]] = {}
    for row in carry.judged:
        judged.setdefault(row.pr, []).append(row.judged)
    prs: list[ModelLandingPrFacts] = []
    for pr in facts.prs:
        controller = held.get(pr.pr)
        if controller is None or controller.head_sha != pr.head_sha:
            prs.append(pr)
            continue
        unread_base = tuple(
            s for s in pr.suspensions if s is EnumLandingSuspension.BASE_UNREAD
        )
        prs.append(
            pr.model_copy(
                update={
                    **{name: getattr(controller, name) for name in CARRIED_PR_FIELDS},
                    # The node's own reading, which the controller's suspensions never lift.
                    "suspensions": (*controller.suspensions, *unread_base),
                    # Neither source can grant ownership the other excluded.
                    "collaborator": pr.collaborator or controller.collaborator,
                    # The watcher sees stacked bases even before the controller
                    # knows about them. Keep the refs in the blocker fingerprint.
                    "parents": tuple(dict.fromkeys(controller.parents + pr.parents)),
                    "open_parents": tuple(
                        dict.fromkeys(controller.open_parents + pr.open_parents)
                    ),
                    "blocker_refs": tuple(
                        dict.fromkeys(controller.blocker_refs + pr.blocker_refs)
                    ),
                    "external_judged": tuple(
                        j
                        for j in judged.get(pr.pr.rpartition("/")[2], ())
                        if j.head_sha == pr.head_sha
                    ),
                }
            )
        )
    values: dict[str, object] = {
        name: getattr(facts, name) for name in ModelLandingFacts.model_fields
    }
    values.update({name: getattr(carry.facts, name) for name in CARRIED_FACT_FIELDS})
    values["prs"] = tuple(prs)
    values["state"] = _bounded_state(carry.facts.state, {pr.pr for pr in prs})
    if overlay is not None and overlay.external_blocker_kinds is not None:
        values["policy"] = carry.facts.policy.model_copy(
            update={
                "external_blocker_kinds": overlay.external_blocker_kinds,
                "external_blocker_unbounded_kinds": overlay.external_blocker_unbounded_kinds
                or (),
                "external_gate_hours": overlay.external_gate_hours,
            }
        )
    return ModelLandingFacts.model_validate(values)


def controller_tick_recorded(
    records: tuple[ModelLandingTickRecord, ...],
    controller_tick: int,
    observed_at: datetime,
) -> bool:
    """Whether a record already carries this controller tick (OMN-23757).

    The key is the controller's tick number with the moment its facts describe: the number alone
    starts again when the controller's state is reset, and a new tick must not read as recorded.
    """
    return any(
        r.controller is not None
        and r.controller.controller_tick == controller_tick
        and r.controller.observed_at == observed_at
        for r in records
    )


class HandlerPrLandingSnapshot:
    """Fill one tick's facts from the declared sources and record them on the bus.

    Every port is injected in tests and by the composed workflow. Without one,
    the handler builds the in-memory default: the shipped example overlay and
    the empty in-memory ports.
    """

    def __init__(
        self,
        *,
        overlay: ModelSnapshotOverlay | None = None,
        facts_source: ProtocolLandingFactsSource | None = None,
        write_source: ProtocolLandingWriteFactsSource | None = None,
        recorder: ProtocolLandingTickRecorder | None = None,
        publisher: ProtocolLandingSnapshotPublisher | None = None,
        controller_source: ProtocolLandingControllerSource | None = None,
        liveness_read: Callable[[UUID, str, str], ModelLandingLivenessFacts]
        | None = None,
        merged_tree_read: MergedTreeReader | None = None,
    ) -> None:
        self._merged_tree_read = merged_tree_read
        self._overlay = default_overlay() if overlay is None else overlay
        self._facts_source = (
            InMemoryLandingFactsSource({}) if facts_source is None else facts_source
        )
        self._write_source = (
            InMemoryLandingWriteFactsSource(())
            if write_source is None
            else write_source
        )
        self._recorder = InMemoryLandingTickRecorder() if recorder is None else recorder
        self._publisher = (
            InMemoryLandingSnapshotPublisher() if publisher is None else publisher
        )
        self._controller_source = controller_source
        self._liveness_read = liveness_read

    def _fill_liveness(
        self, facts: ModelLandingFacts, correlation_id: UUID
    ) -> ModelLandingFacts:
        read = self._liveness_read
        if read is None:
            return facts
        prs: list[ModelLandingPrFacts] = []
        for pr in facts.prs:
            fact = pr.liveness
            if pr.state is EnumLandingPrState.OPEN and (
                fact is None
                or fact.head_sha != pr.head_sha
                or fact.read is not EnumLivenessRead.READ
            ):
                fact = read(correlation_id, pr.pr, pr.head_sha)
                pr = pr.model_copy(update={"liveness": fact})
            prs.append(pr)
        return facts.model_copy(update={"prs": tuple(prs)})

    def _fill_merged_tree(self, facts: ModelLandingFacts) -> ModelLandingFacts:
        """Read each open PR's merged-tree fact and expect it of every PR (OMN-27385).

        A check the PR already carries is kept while it still names the base head just read.
        """
        read = self._merged_tree_read
        if read is None:
            return facts
        prs: list[ModelLandingPrFacts] = []
        for pr in facts.prs:
            if pr.state is EnumLandingPrState.OPEN:
                fact = read(pr.pr, pr.head_sha)
                old = pr.merged_tree
                if (
                    fact is not None
                    and old is not None
                    and old.check is not None
                    and old.base_head == fact.base_head
                ):
                    fact = fact.model_copy(update={"check": old.check})
                pr = pr.model_copy(update={"merged_tree": fact})
            prs.append(pr)
        policy = facts.policy.model_copy(update={"merged_tree_read_expected": True})
        return facts.model_copy(update={"prs": tuple(prs), "policy": policy})

    def handle(
        self, request: ModelLandingSnapshotRequest
    ) -> ModelLandingSnapshotResult:
        try:
            facts = self._facts_source.read_facts(request.tick)
        except SnapshotSourceError as exc:
            return self._fail(request, EnumSnapshotFailureReason.FACTS_UNREAD, str(exc))
        if facts is None:
            return self._fail(
                request,
                EnumSnapshotFailureReason.FACTS_UNREAD,
                f"{self._facts_source.name} holds no facts for tick {request.tick}",
            )
        if facts.tick != request.tick:
            return self._fail(
                request,
                EnumSnapshotFailureReason.TICK_MISMATCH,
                f"{self._facts_source.name} returned tick {facts.tick} for tick {request.tick}",
            )
        if any(r.tick == request.tick for r in self._recorder.recorded()):
            return self._fail(
                request,
                EnumSnapshotFailureReason.TICK_ALREADY_RECORDED,
                f"tick {request.tick} is recorded; a record is never replaced",
            )
        try:
            write = self._write_source.read_write_facts(
                {p.pr: p.head_sha for p in facts.prs}
            )
        except SnapshotSourceError as exc:
            return self._fail(
                request, EnumSnapshotFailureReason.WRITE_FACTS_UNREAD, str(exc)
            )
        filled, node_ids, run_ids = fill_write_facts(facts, write)
        carry: ModelLandingControllerCarry | None = None
        if self._controller_source is not None:
            try:
                carry = self._controller_source.read_carry()
            except ControllerTickOpenError as exc:
                return self._fail(
                    request, EnumSnapshotFailureReason.CONTROLLER_TICK_OPEN, str(exc)
                )
            except ControllerStateStaleError as exc:
                return self._fail(
                    request, EnumSnapshotFailureReason.CONTROLLER_STATE_STALE, str(exc)
                )
            except SnapshotSourceError as exc:
                return self._fail(
                    request, EnumSnapshotFailureReason.CONTROLLER_STATE_UNREAD, str(exc)
                )
            if controller_tick_recorded(
                self._recorder.recorded(), carry.controller_tick, carry.observed_at
            ):
                return ModelLandingSnapshotResult(
                    correlation_id=request.correlation_id,
                    tick=request.tick,
                    status=EnumSnapshotStatus.ALREADY_RECORDED,
                )
            filled = carry_controller_state(filled, carry, self._overlay)
        try:
            filled = self._fill_liveness(filled, request.correlation_id)
        except Exception as exc:  # A failed liveness publish leaves the tick retryable.
            return self._fail(
                request,
                EnumSnapshotFailureReason.PUBLISH_FAILED,
                f"liveness read: {type(exc).__name__}: {str(exc)[:200]}",
            )
        filled = self._fill_merged_tree(filled)
        provenance = f"{self._facts_source.name}+{self._write_source.name}"
        if carry is not None and self._controller_source is not None:
            provenance += f"+{self._controller_source.name}"
        record = ModelLandingTickRecord(
            correlation_id=request.correlation_id,
            tick=request.tick,
            facts=filled,
            provenance=provenance,
            controller=decisions_of(carry) if carry is not None else None,
        )
        limit = self._overlay.record_max_bytes
        size = len(record.model_dump_json().encode())
        if limit is not None and size > limit:
            return self._fail(
                request,
                EnumSnapshotFailureReason.RECORD_TOO_LARGE,
                f"tick {request.tick}'s record is {size} bytes, over the overlay's record_max_bytes {limit}",
            )
        try:
            self._publisher.publish(self._overlay.record_topic, record)
        except (
            Exception
        ) as exc:  # the broker refused or the bus was unreachable: nothing is recorded
            return self._fail(
                request,
                EnumSnapshotFailureReason.PUBLISH_FAILED,
                f"{type(exc).__name__}: {str(exc)[:200]}",
            )
        self._recorder.record(record)
        return ModelLandingSnapshotResult(
            correlation_id=request.correlation_id,
            tick=request.tick,
            status=EnumSnapshotStatus.RECORDED,
            record=record,
            node_ids_filled=node_ids,
            run_ids_filled=run_ids,
        )

    def _fail(
        self,
        request: ModelLandingSnapshotRequest,
        reason: EnumSnapshotFailureReason,
        detail: str,
    ) -> ModelLandingSnapshotResult:
        try:
            self._publisher.publish(
                self._overlay.failed_topic,
                ModelLandingSnapshotFailedEvent(
                    correlation_id=request.correlation_id,
                    tick=request.tick,
                    reason=reason,
                    detail=detail,
                ),
            )
        except (
            Exception
        ) as exc:  # the bus that refused the record may refuse the failed event too
            detail = (
                f"{detail}; the failed event was not published: {type(exc).__name__}"
            )
        return ModelLandingSnapshotResult(
            correlation_id=request.correlation_id,
            tick=request.tick,
            status=EnumSnapshotStatus.FAILED,
            failure_reason=reason,
            failure_detail=detail,
        )


__all__: list[str] = [
    "CARRIED_FACT_FIELDS",
    "CARRIED_PR_FIELDS",
    "HandlerPrLandingSnapshot",
    "carry_controller_state",
    "controller_tick_recorded",
    "default_overlay",
    "fill_write_facts",
]
