"""HandlerDodVerify — DoD evidence verification compute node.

Simple compute: load contract -> run evidence checks -> emit report.
Not a multi-phase FSM — single-shot computation.

When callers provide pre-collected ``evidence_results``, the handler is pure
(no I/O). When ``evidence_results`` is None, the handler uses
EvidenceCollector to load the ticket contract and run checks — this is the
primary execution path for RuntimeLocal and onex run-node invocations.
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Mapping
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final, Protocol

import yaml

from omnimarket.enums.enum_check_proof_class import EnumCheckProofClass
from omnimarket.enums.enum_dod_acceptance_basis import EnumDodAcceptanceBasis
from omnimarket.enums.enum_dod_verify_execution_audience import (
    EnumDodVerifyExecutionAudience,
)
from omnimarket.enums.enum_dod_verify_unresolved_cause import (
    EnumDodVerifyUnresolvedCause,
)
from omnimarket.models.model_criteria_drift import (
    ModelCriteriaCheck,
)
from omnimarket.models.model_local_done_gate_receipt_store import (
    receipt_from_results,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_acceptance_summary import (
    ModelDodAcceptanceSummary,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_contract_subject import (
    ModelDodContractSubject,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_completed_event import (
    ModelDodVerifyCompletedEvent,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_start_command import (
    ModelDodVerifyStartCommand,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_state import (
    EnumDodVerifyStatus,
    EnumEvidenceCheckStatus,
    EnumEvidenceUnverifiableCause,
    ModelDodVerifyState,
    ModelEvidenceCheckResult,
)
from omnimarket.nodes.node_dod_verify.models.model_durable_evidence_gate import (
    EnumDurableEvidenceCheck,
    ModelDurableEvidenceGateRun,
)
from omnimarket.nodes.node_dod_verify.services.covered_verdicts import (
    covering_verdict,
)
from omnimarket.nodes.node_dod_verify.services.covered_verdicts import (
    keep as keep_verdict,
)
from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    ProtocolDodTicketCriteriaReader,
    invalidate_drifted_results,
)
from omnimarket.nodes.node_dod_verify.services.criterion_results import (
    resolve_criterion_results,
)
from omnimarket.nodes.node_dod_verify.services.dispatch_budget import (
    DISPATCH_BUDGET_MARKER,
    START_BUDGET_ENV,
    budget_is_open,
    dispatch_budget,
    on_merge_budget_s,
    start_budget_s,
)

if TYPE_CHECKING:
    from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
        EvidenceCollector,
    )

logger = logging.getLogger(__name__)

# OMN-20886: the gate checks the dod_verify skill names as its pre-Done checks.
# The gate's released, repair-to-ratchet and done-class checks read the
# ticket's labels and decide the Linear transition itself; they are evaluated
# but are not checks of this verdict.
DURABLE_GATE_VERDICT_CHECKS: tuple[EnumDurableEvidenceCheck, ...] = (
    EnumDurableEvidenceCheck.RECEIPT_TRACKED,
    EnumDurableEvidenceCheck.CONTRACT_CITES_MERGE_COMMIT,
    EnumDurableEvidenceCheck.CONTRACT_ON_OCC_MAIN,
)


_GATE_READ_FAULTS: Final = {
    EnumDodVerifyUnresolvedCause.CHECK_RUN_READ_FAILED: (
        EnumEvidenceUnverifiableCause.CHECK_RUN_READ_FAILED
    ),
    EnumDodVerifyUnresolvedCause.TICKET_UNAVAILABLE: (
        EnumEvidenceUnverifiableCause.TICKET_UNAVAILABLE
    ),
}


def durable_gate_check_results(
    gate_run: ModelDurableEvidenceGateRun,
) -> list[ModelEvidenceCheckResult]:
    """The gate's verdict checks as evidence results, in the gate's order."""
    results: list[ModelEvidenceCheckResult] = []
    for check in gate_run.result.checks:
        if check.check not in DURABLE_GATE_VERDICT_CHECKS:
            continue
        message = check.message
        if (
            not check.passed
            and gate_run.ticket_read_detail
            and check.unresolved_cause
            is not EnumDodVerifyUnresolvedCause.TICKET_UNAVAILABLE
        ):
            message = f"{message} (ticket unreadable: {gate_run.ticket_read_detail})"
        read_fault = (
            None
            if check.passed or check.unresolved_cause is None
            else _GATE_READ_FAULTS.get(check.unresolved_cause)
        )
        results.append(
            ModelEvidenceCheckResult(
                evidence_id=f"durable_gate::{check.check.value}",
                description=f"DurableEvidenceGate {check.check.value}",
                status=(
                    EnumEvidenceCheckStatus.VERIFIED
                    if check.passed
                    else EnumEvidenceCheckStatus.SKIPPED
                    if read_fault
                    else EnumEvidenceCheckStatus.FAILED
                ),
                unverifiable_cause=read_fault,
                message=message,
            )
        )
    return results


def _deferred_for_budget(result: ModelEvidenceCheckResult) -> bool:
    """A check the dispatch budget did not start, told apart from a check's own timeout."""
    return (
        result.unverifiable_cause is EnumEvidenceUnverifiableCause.CHECK_BUDGET_EXCEEDED
        and (result.message or "").startswith(DISPATCH_BUDGET_MARKER)
    )


def deferred_gate_check_results() -> list[ModelEvidenceCheckResult]:
    """The gate's verdict checks of a run whose budget was spent before the gate (OMN-27905)."""
    return [
        ModelEvidenceCheckResult(
            evidence_id=f"durable_gate::{check.value}",
            description=f"DurableEvidenceGate {check.value}",
            status=EnumEvidenceCheckStatus.SKIPPED,
            unverifiable_cause=EnumEvidenceUnverifiableCause.CHECK_BUDGET_EXCEEDED,
            message=(
                f"{DISPATCH_BUDGET_MARKER} an earlier check of this run was deferred "
                "for the dispatch budget, so the DurableEvidenceGate was not run and "
                "this check was not evaluated. This still blocks a Done-flip."
            ),
        )
        for check in DURABLE_GATE_VERDICT_CHECKS
    ]


_CONTRACT: Final = Path(__file__).resolve().parents[1] / "contract.yaml"
_VERDICT_EVENT_TYPE: Final = "dod_verify.completed"


class ProtocolVerdictPublisher(Protocol):
    """Sends a verdict on the bus; the caller that owns the broker injects it (OMN-26729)."""

    def publish(
        self,
        *,
        topic: str,
        event_type: str,
        payload: Mapping[str, object],
        event_id: str,
        correlation_id: str | None = None,
        partition_key: str | None = None,
    ) -> bool: ...


class HandlerDodVerify:
    """Handler for DoD evidence verification.

    When ``evidence_results`` are provided, behaves as pure logic (no I/O).
    When ``evidence_results`` is None, loads the ticket contract and runs
    evidence checks via EvidenceCollector.
    """

    def __init__(
        self,
        *,
        ticket_reader: ProtocolDodTicketCriteriaReader | None = None,
        verdict_publisher: ProtocolVerdictPublisher | None = None,
    ) -> None:
        """``ticket_reader`` reads the live ticket for the criteria-drift check
        (OMN-20858); None means the Linear effect. ``verdict_publisher`` sends a
        local_done_gate verdict on the bus (OMN-26729); None publishes nothing."""
        self._ticket_reader = ticket_reader
        self._verdict_publisher = verdict_publisher

    def handle(
        self,
        payload: ModelDodVerifyStartCommand | dict[str, object],
        *,
        evidence_results: list[ModelEvidenceCheckResult] | None = None,
    ) -> ModelDodVerifyState | dict[str, object]:
        """Run DoD evidence verification and return final state.

        Supports two calling conventions:
        - Typed: handle(ModelDodVerifyStartCommand, ...) -> ModelDodVerifyState
        - RuntimeLocal shim: handle(dict) -> dict  (required by RuntimeLocal contract)

        OMN-13253: the first parameter is named ``payload`` so the RuntimeLocal
        adapter's single-parameter dispatch passes the validated command/dict
        positionally instead of keyword-fanning the model fields, and
        ``evidence_results`` is keyword-only so the adapter sees exactly one
        positional parameter.
        """
        if isinstance(payload, dict):
            return self._handle_dict(payload)
        return self._handle_typed(payload, evidence_results)

    def _handle_dict(self, payload: dict[str, object]) -> dict[str, object]:
        """RuntimeLocal shim — translates dict in/out to typed handle."""
        command = ModelDodVerifyStartCommand(**payload)
        state = self._handle_typed(command)
        return state.model_dump(mode="json")

    def _make_collector(self) -> EvidenceCollector:
        """Create an EvidenceCollector instance. Override in tests to mock."""
        from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
            EvidenceCollector,
        )

        return EvidenceCollector(ticket_reader=self._ticket_reader)

    def _handle_typed(
        self,
        command: ModelDodVerifyStartCommand,
        evidence_results: list[ModelEvidenceCheckResult] | None = None,
    ) -> ModelDodVerifyState:
        """Run DoD evidence verification and return final state.

        Canonical typed entry point. Accepts a start command and optional
        pre-collected evidence results. When evidence_results is None,
        loads the contract and collects evidence automatically.

        OMN-18901: the returned state carries the run window, because the
        runtime publishes this returned model on the node's declared terminal
        topic and the projection consuming it requires both timestamps. Read
        before any evidence is collected, so the window spans the actual work
        rather than starting after the slowest part of it.
        """
        started_at = datetime.now(tz=UTC)
        run_budget_s = on_merge_budget_s() if budget_is_open() else start_budget_s()
        # OMN-27919: a duplicate record of a ticket verified to a decided verdict inside
        # the overlay-declared window is answered from that verdict, under its own ids.
        caller_supplied_evidence = evidence_results is not None
        if evidence_results is None:
            covering = covering_verdict(command)
            if covering is not None:
                covered, first_correlation_id = covering
                # OMN-27905: a verdict a smaller budget cut short does not answer a
                # record with a larger one.
                cut = any(
                    check.unverifiable_cause
                    is EnumEvidenceUnverifiableCause.CHECK_BUDGET_EXCEEDED
                    for check in covered.checks
                )
                if not (cut and (run_budget_s or 0) > (covered.dispatch_budget_s or 0)):
                    logger.info(
                        "dod_verify_covered_duplicate ticket=%s correlation_id=%s "
                        "covered_by=%s status=%s",
                        command.ticket_id,
                        command.correlation_id,
                        first_correlation_id,
                        covered.status.value,
                    )
                    return covered
        contract_subject: ModelDodContractSubject | None = None
        contract_groups: list[
            tuple[ModelDodContractSubject, list[ModelEvidenceCheckResult]]
        ] = []
        # OMN-17022: the first PR/repo lookup failure of this run, as a typed
        # cause. None on the caller-supplied ``evidence_results`` path, which
        # never performed a lookup at all.
        lookup_failure_cause: EnumDodVerifyUnresolvedCause | None = None
        lookup_failure_code: str | None = None
        # OMN-20153: what the collector derived from the ticket contract's
        # accepted falsifiers. Stays None on the caller-supplied
        # ``evidence_results`` path and on a goal-scoped run, neither of which
        # loads a ticket contract, so "not measured" is never "no checks".
        acceptance_summary: ModelDodAcceptanceSummary | None = None
        # OMN-20858: what the criteria-drift check established. None on the
        # caller-supplied path, a goal-scoped run, a collector that never
        # measured it, and a contract recording no criteria, so "not measured"
        # is never "no drift".
        criteria_check: ModelCriteriaCheck | None = None
        execution_audience = command.execution_audience
        if execution_audience is None and evidence_results is None:
            evidence_results = [
                ModelEvidenceCheckResult(
                    evidence_id="execution_audience",
                    description="Authorized DoD evidence execution audience",
                    status=EnumEvidenceCheckStatus.FAILED,
                    message=(
                        "EXECUTION_AUDIENCE_REQUIRED: node_dod_verify refused "
                        "before loading the contract or executing any evidence. "
                        "Set execution_audience to 'hosted' or "
                        "'local_done_gate'."
                    ),
                )
            ]
        # OMN-25856: a hosted start command is bounded as a whole, by a budget
        # the overlay declares. Without one the command refuses to start: no
        # check runs, because a default is what let the sum outrun the deadline.
        budget_stack = ExitStack()
        budget_refused = False
        second_read_skipped = False
        if (
            evidence_results is None
            and execution_audience is EnumDodVerifyExecutionAudience.HOSTED
            and not budget_is_open()
        ):
            declared_budget_s = start_budget_s()
            if declared_budget_s is None:
                budget_refused = True
                evidence_results = []
            else:
                budget_stack.enter_context(dispatch_budget(declared_budget_s))
        if evidence_results is None:
            assert execution_audience is not None
            collector = self._make_collector()
            if command.lab_checks_by_record:
                collector.lab_checks_by_record = True
            # OMN-23198: the collector builds lock-exact environments for the
            # run; whatever way the run ends they are removed here, so a lab
            # host never accumulates them. ``getattr`` for the stub seam.
            try:
                if command.goal_id is not None:
                    assert command.contract_schema_version is not None
                    evidence_results = collector.collect_inline(
                        ticket_id=command.ticket_id,
                        dod_evidence=command.dod_evidence,
                        goal_id=command.goal_id,
                        contract_schema_version=command.contract_schema_version,
                        execution_audience=execution_audience,
                    )
                else:
                    # OMN-23771: only passed when set, so a stub collector that
                    # predates the argument is called as it always was.
                    full_contract = (
                        {"full_contract_path": command.full_contract_path}
                        if command.full_contract_path is not None
                        else {}
                    )
                    evidence_results = collector.collect(
                        ticket_id=command.ticket_id,
                        contract_path=command.contract_path,
                        execution_audience=execution_audience,
                        **full_contract,
                    )
                # ``getattr`` because ``_make_collector`` is the documented seam a
                # dozen suites replace with a stub; a stub that never derived
                # anything reads as "not measured", never as "no checks".
                acceptance_summary = getattr(collector, "acceptance_summary", None)
                contract_subject = getattr(collector, "contract_subject", None)
                contract_groups = list(getattr(collector, "contract_groups", []))
                # OMN-17022: read the same way — typed provenance the collector
                # already holds, never a message string parsed back out.
                lookup_failure_cause = collector.lookup_failure_cause
                lookup_failure_code = collector.lookup_failure_code
                # OMN-27905: with a check deferred for budget the verdict cannot
                # pass, so the gate and the second ticket read are not run: both
                # run outside the budget and took the dispatch past its deadline.
                second_read_skipped = any(
                    _deferred_for_budget(r)
                    for r in evidence_results
                    if not r.is_disposition
                )
                if second_read_skipped:
                    # Recorded only where ``run_durable_gate`` would have run it.
                    if getattr(collector, "_durable_gate_inputs", None) is not None:
                        evidence_results = [
                            *evidence_results,
                            *deferred_gate_check_results(),
                        ]
                else:
                    # OMN-20886: the DurableEvidenceGate runs on the auto-resolved
                    # path, so its three pre-Done checks are checks of this verdict.
                    # ``getattr`` for the same stub seam as above: a stub that never
                    # resolved a contract runs no gate.
                    run_durable_gate = getattr(collector, "run_durable_gate", None)
                    gate_run = (
                        run_durable_gate() if callable(run_durable_gate) else None
                    )
                    if isinstance(gate_run, ModelDurableEvidenceGateRun):
                        evidence_results = [
                            *evidence_results,
                            *durable_gate_check_results(gate_run),
                        ]
                    # OMN-20858: the second ticket read, taken after the checks ran. A
                    # stub collector that never measured it, or one that hands back
                    # anything but the typed check, reads as "not measured".
                    finish_criteria = getattr(collector, "finish_criteria_check", None)
                    finished = finish_criteria() if callable(finish_criteria) else None
                    criteria_check = (
                        finished if isinstance(finished, ModelCriteriaCheck) else None
                    )
            finally:
                budget_stack.close()
                close_collector = getattr(collector, "close", None)
                if callable(close_collector):
                    close_collector()
        budget_stack.close()

        # OMN-20858: a pass that rests on a criterion the ticket no longer carries
        # in the text it was accepted against stops counting before anything is
        # tallied, so no count below can include it.
        checks = invalidate_drifted_results(evidence_results, criteria_check)
        executable_checks = [r for r in checks if not r.is_disposition]

        verified = sum(
            1 for r in executable_checks if r.status == EnumEvidenceCheckStatus.VERIFIED
        )
        failed = sum(
            1 for r in executable_checks if r.status == EnumEvidenceCheckStatus.FAILED
        )
        skipped = sum(
            1 for r in executable_checks if r.status == EnumEvidenceCheckStatus.SKIPPED
        )
        # OMN-15382: a superseded item is neither executed nor a failure — it
        # is excluded from the failure count (and from "all skipped" below)
        # entirely; the superseding item's own checks carry the verdict.
        superseded = sum(
            1
            for r in executable_checks
            if r.status == EnumEvidenceCheckStatus.SUPERSEDED
        )
        # OMN-16788: skips that are credential-reachability facts, not
        # deliberate ones. These carry a typed ``unverifiable_cause`` and are
        # the reason the SKIPPED branch below had to grow a new arm: an
        # ORDINARY skip is intentionally non-blocking (OMN-16087's
        # non-merged assertion; a disabled live-PR check), so degrading an
        # unreadable check from FAILED to a plain SKIPPED would have turned
        # OMN-15715's fail-closed refusal into a fail-OPEN pass the moment
        # any sibling check verified. Counted separately so the failure count
        # stays clean (the check did not fail) while the verdict stays
        # blocked (the check was never proven).
        unverifiable = [
            r for r in executable_checks if r.unverifiable_cause is not None
        ]
        check_read_faults = [
            r
            for r in unverifiable
            if r.unverifiable_cause
            is EnumEvidenceUnverifiableCause.CHECK_RUN_READ_FAILED
        ]
        ticket_read_faults = [
            r
            for r in unverifiable
            if r.unverifiable_cause is EnumEvidenceUnverifiableCause.TICKET_UNAVAILABLE
        ]
        # OMN-15391: executed, exited 0, and its exit status cannot depend on
        # the product change — a bare ``gh pr view`` (green for every PR on
        # GitHub) or a ticket-independent foreign suite. It is provenance, and
        # provenance is not completion, so it is counted on its own axis and
        # never folded into ``verified``.
        non_probative = sum(
            1
            for r in executable_checks
            if r.status == EnumEvidenceCheckStatus.NON_PROBATIVE
        )
        # OMN-15911: how many of the passing checks actually executed the
        # claimed behavior. The orthogonal question to ``non_probative``:
        # that one asks whether a check's exit status CAN depend on the
        # product change, this one asks what a check that PASSED bound.
        #
        # Both conjuncts are load-bearing. VERIFIED alone counts a merge-state
        # read; BEHAVIOR alone counts a test run that FAILED. Only their
        # conjunction is a proof, and a consuming lane that flips a ticket Done
        # on this tally needs it to be >= 1 — a green run whose every check is
        # an asserted `gh pr view … | grep -q MERGED` is probative under
        # OMN-15391 and still a statement about GitHub, not about the system.
        behavior_proving = sum(
            1
            for r in executable_checks
            if r.status == EnumEvidenceCheckStatus.VERIFIED
            and r.proof_class == EnumCheckProofClass.BEHAVIOR
        )
        # OMN-18135 AC4: counted alongside, never added into, the line above.
        readback_proving = sum(
            1
            for r in executable_checks
            if r.status == EnumEvidenceCheckStatus.VERIFIED
            and r.proof_class == EnumCheckProofClass.READBACK
        )

        # OMN-15390: ``total_checks`` is the VERDICT-BEARING denominator, so a
        # fully-repaired contract reads N/N rather than N/(N+superseded). A
        # superseded entry was not executed and cannot pass, so leaving it in
        # the denominator makes a correctly-repaired contract permanently
        # report a shortfall (OMN-15192 reads 12/12, not 12/14) — the exact
        # signal an operator uses to decide whether a ticket is closeable.
        # The superseded entries stay in ``checks`` (and in ``superseded_count``)
        # so the receipt still shows the repair rather than hiding it.
        # OMN-17323: the SECOND class of entry that carries no product-dependent
        # verdict, excluded on exactly the reasoning above. An unbindable
        # ``::pr-live-state`` overlay is not a criterion the TICKET declared —
        # it is one the VERIFIER auto-derives for every evidence item, and this
        # one skipped because the verifier's own binder derived no (repo, pr)
        # pair. It was never executed and can never pass, so counting it in the
        # denominator reports the tool's inability as the ticket's shortfall.
        #
        # This is load-bearing, not cosmetic: OMN-16434 auto-mints
        # ``dod-occ-diff-derived-behavior-proof`` onto every new OCC companion,
        # so every freshly-minted companion carried exactly one guaranteed
        # unbindable overlay and the OMN-16821 autoclose flip equality
        # (``verified + non_probative == total``) was unsatisfiable BY
        # CONSTRUCTION for the whole corpus — 24 consecutive scheduled runs,
        # ~660 companion scans, FLIP=0 in every one.
        #
        # Deliberately narrow. The three other SKIPPED shapes — a
        # live-PR-check-disabled skip, an OMN-16087 intentional non-merged
        # assertion, and an OMN-16788 ``unverifiable_cause`` skip — carry no
        # marker, stay in the denominator, and keep blocking on their existing
        # terms.
        unbindable_overlays = sum(
            1 for r in executable_checks if r.unbindable_derived_overlay
        )
        non_superseded_total = len(executable_checks) - superseded - unbindable_overlays
        # The marker is only valid on a SKIPPED result (enforced on the model),
        # so every excluded overlay is also inside ``skipped``. Both sides of
        # the "everything was skipped" comparison below must therefore drop
        # them, or a single genuine skip alongside one overlay stops matching
        # and falls through to VERIFIED with zero verified checks — a fail-OPEN
        # introduced by the exclusion itself. ``skipped_count`` on the state
        # keeps the raw tally; only this comparison uses the narrowed one.
        verdict_bearing_skipped = skipped - unbindable_overlays
        unresolved_cause: EnumDodVerifyUnresolvedCause | None = None
        if criteria_check is not None and criteria_check.unavailable_reason:
            # OMN-20858. The contract is pinned to criteria, and the live ticket
            # that says whether those pins still hold could not be read. An
            # unreadable ticket is never an unchanged one: nothing the run
            # verified can be attributed to the criteria the ticket carries
            # today, so it is run-wide and antecedent.
            overall = EnumDodVerifyStatus.UNRESOLVED
            unresolved_cause = EnumDodVerifyUnresolvedCause.TICKET_UNAVAILABLE
        elif check_read_faults and failed == 0:
            # The durable gate re-reads checks after collection. That read can
            # fault even when evidence already verified; it still cannot
            # establish the newest check's conclusion or authorize closure.
            overall = EnumDodVerifyStatus.UNRESOLVED
            unresolved_cause = EnumDodVerifyUnresolvedCause.CHECK_RUN_READ_FAILED
            lookup_failure_code = lookup_failure_code or check_read_faults[0].message
        elif ticket_read_faults and failed == 0:
            # OMN-28325. Where causes meet: the criteria read above wins (it
            # voids every result), then a check-run fault (retry eligible), then
            # this one. A check that really failed wins over both gate faults.
            overall = EnumDodVerifyStatus.UNRESOLVED
            unresolved_cause = EnumDodVerifyUnresolvedCause.TICKET_UNAVAILABLE
        elif lookup_failure_cause is not None and verified == 0:
            # OMN-17022 (off-rails A15). The run could not resolve the PR or
            # repo binding its checks are written against, and NOTHING verified.
            # Every check that needed the binding returned ``(False, "cannot
            # resolve …")``, which the collector renders as a FAILED check — so
            # the run reported a substantive red for evidence it never looked
            # at. That is exactly how OMN-14993 was recorded: ``failed``, with
            # ``PR_LOOKUP_FAILED`` buried in a message, when three merged PRs
            # existed the whole time. It is a tooling defect, not missing work.
            #
            # UNRESOLVED is not a relaxation — it blocks a Done-flip on the same
            # terms FAILED does, and ``_build_receipt`` still writes FAIL and the
            # CLI still exits 1. What changes is that the outcome is now typed,
            # so reconciliation can refuse to retry it (a retry reproduces a
            # binding defect exactly) instead of spending the backoff budget.
            #
            # ``verified == 0`` is the guard that keeps this narrow: if any
            # check DID prove something, a red alongside it is a real red and
            # the FAILED arm below keeps it.
            overall = EnumDodVerifyStatus.UNRESOLVED
            unresolved_cause = lookup_failure_cause
        elif failed > 0:
            overall = EnumDodVerifyStatus.FAILED
        elif verified == 0 and non_probative > 0:
            # OMN-15391 — the refusal, and the reason it is SKIPPED rather than
            # FAILED. Nothing went wrong: every check ran and exited 0. What is
            # missing is a check whose exit status could have gone the other
            # way for a product reason, so the run has no evidence to report,
            # not a red to report. SKIPPED is the gap-comment lane — the CLI
            # still exits 1 and ``_build_receipt`` still writes ``FAIL``, so a
            # Done flip is refused either way; the distinction is what an
            # operator is told to do about it.
            #
            # Ordered ahead of the supersession backstop below on purpose: a
            # supersession whose carrier turned out to be provenance lands here
            # with the specific diagnosis rather than the generic one. Both are
            # non-flip, so the ordering trades no strictness for legibility.
            overall = EnumDodVerifyStatus.SKIPPED
        elif superseded > 0 and verified == 0:
            # OMN-15390 anti-laundering BACKSTOP, and the reason it is FAILED
            # rather than SKIPPED: supersession may remove a FALSE red, never
            # manufacture a green.
            #
            # This is NOT the primary guard, and must not be mistaken for one:
            # a GLOBAL ``verified == 0`` is defeated by any single unrelated
            # passing sibling, so on its own it only caught the degenerate
            # all-superseded contract. The real rule is per-edge and lives in
            # the collector — ``EvidenceCollector._supersession_is_in_effect``
            # retires a target only when the superseding item is itself
            # VERIFIED, so a ``checks: []`` / skipping / failing marker item
            # retires nothing and its target executes normally.
            #
            # That makes this branch unreachable via the collector path
            # (SUPERSEDED implies a VERIFIED carrier implies ``verified > 0``;
            # asserted by ``test_a_superseded_entry_always_implies_a_verified
            # _carrier_across_the_whole_domain``). It is retained because
            # ``_handle_typed`` also accepts caller-supplied
            # ``evidence_results``, and that path has no such invariant — it
            # fails closed here rather than receipting a PASS built purely out
            # of supersessions.
            overall = EnumDodVerifyStatus.FAILED
        elif unverifiable:
            # OMN-16788: at least one check could not be EVALUATED — the
            # verifying credential was not permitted to read its evidence.
            # Not FAILED (nothing was found wanting) and emphatically not
            # VERIFIED (nothing was proven). This is the arm that preserves
            # OMN-15715 D1's fail-closed intent through the degrade: the
            # ticket cannot flip on evidence no one read.
            overall = EnumDodVerifyStatus.SKIPPED
        elif (
            command.goal_id is not None
            and not executable_checks
            and any(result.is_disposition for result in checks)
        ):
            # A disposition is durable caller evidence, not an executable
            # verifier check. Report the run as collected so the shared core
            # reducer reaches NO_CHECKS_RUN over the empty executable set.
            overall = EnumDodVerifyStatus.VERIFIED
        elif (
            non_superseded_total == 0 or verdict_bearing_skipped == non_superseded_total
        ):
            # Either no verdict-bearing entry remains at all (only superseded
            # entries and/or OMN-17323 unbindable overlays), or every one that
            # does was skipped — do not claim VERIFIED. The first disjunct is
            # what keeps the OMN-17323 exclusion from manufacturing a green out
            # of a contract whose only entries are unbindable overlays.
            overall = EnumDodVerifyStatus.SKIPPED
        else:
            overall = EnumDodVerifyStatus.VERIFIED

        # OMN-20153: the DoD verdict requires the author's own falsifier checks.
        # Two refusals, both only ever DOWNGRADING a VERIFIED verdict, never
        # upgrading anything:
        #
        # * a derived falsifier item that is not VERIFIED (a plain skip is
        #   otherwise non-blocking) means a criterion the author declared was
        #   not proven, so the run is SKIPPED, not VERIFIED;
        # * a contract with no runnable falsifier that reads VERIFIED with every
        #   passing check a PR-state probe or a readback
        #   passed on "the change landed" alone, so it is SKIPPED with
        #   NO_ACCEPTANCE_CHECKS rather than reported as proven. A ticket
        #   carrying a behavior-proving check, or a check of a kind the
        #   classifier cannot place, keeps its verdict and only gains the basis
        #   field that says what it rests on.
        acceptance_basis: EnumDodAcceptanceBasis | None = (
            acceptance_summary.basis if acceptance_summary is not None else None
        )
        unproven_falsifier_ids: list[str] = []
        no_acceptance_demotion = False
        if acceptance_summary is not None and overall == EnumDodVerifyStatus.VERIFIED:
            verified_ids = {
                r.evidence_id
                for r in executable_checks
                if r.status == EnumEvidenceCheckStatus.VERIFIED
            }
            # Provenance-or-readback only: every check that verified is a
            # PR-state probe or a content read at a pinned ref (the
            # machine-made evidence the audit counted). None of them
            # executes the claimed behavior (OMN-18135: a readback never proves
            # behavior), and with no author-declared falsifier there is nothing
            # to say the readback answers a live-state criterion. A check of an
            # unclassifiable kind is left alone, so a hand-authored contract
            # keeps the verdict it always had.
            provenance_only = all(
                r.proof_class
                in (
                    EnumCheckProofClass.MERGE_STATE,
                    EnumCheckProofClass.READBACK,
                )
                for r in executable_checks
                if r.status == EnumEvidenceCheckStatus.VERIFIED
            )
            unproven_falsifier_ids = [
                item_id
                for item_id in acceptance_summary.derived_item_ids
                if item_id not in verified_ids
            ]
            if unproven_falsifier_ids:
                overall = EnumDodVerifyStatus.SKIPPED
            elif (
                acceptance_basis is not EnumDodAcceptanceBasis.FALSIFIER_CHECKS
                and behavior_proving == 0
                and provenance_only
            ):
                overall = EnumDodVerifyStatus.SKIPPED
                no_acceptance_demotion = True

        # OMN-17427: a binding's author cannot accept it, even with passing checks.
        self_acceptance_demotion = False
        if (
            acceptance_summary is not None
            and acceptance_summary.self_accepted_bindings
            and overall == EnumDodVerifyStatus.VERIFIED
        ):
            overall = EnumDodVerifyStatus.SKIPPED
            self_acceptance_demotion = True

        # OMN-20070: a repo-owned contract binds every declared criterion, so
        # a criterion no item binds is unproven. This rule used to live only
        # in omnimarket's own contract-binds test.
        unbound_demotion = False
        if (
            acceptance_summary is not None
            and acceptance_summary.unbound_criteria
            and overall == EnumDodVerifyStatus.VERIFIED
        ):
            overall = EnumDodVerifyStatus.SKIPPED
            unbound_demotion = True

        # OMN-20858: the live criteria are not the ones the contract was accepted
        # against. Only ever DOWNGRADES a VERIFIED or SKIPPED verdict to the
        # refusal; a verdict that already failed or could not be resolved keeps
        # its status and gains the drift in its message.
        criteria_drift_refused = criteria_check is not None and criteria_check.refused
        if criteria_drift_refused and overall in (
            EnumDodVerifyStatus.VERIFIED,
            EnumDodVerifyStatus.SKIPPED,
        ):
            overall = EnumDodVerifyStatus.SKIPPED

        # OMN-25856: checks the dispatch budget did not start are reported, never
        # counted as passed. Distinguished from a single check's own timeout by
        # the marker the collector writes only for a spent budget.
        budget_deferred = [r for r in executable_checks if _deferred_for_budget(r)]
        budget_checks_run: int | None = None
        budget_checks_not_run: int | None = None
        if budget_refused:
            overall = EnumDodVerifyStatus.UNRESOLVED
            unresolved_cause = EnumDodVerifyUnresolvedCause.DISPATCH_BUDGET_NOT_DECLARED
        elif budget_deferred:
            budget_checks_not_run = len(budget_deferred)
            budget_checks_run = len(executable_checks) - budget_checks_not_run
            if failed == 0 and overall is not EnumDodVerifyStatus.UNRESOLVED:
                overall = EnumDodVerifyStatus.UNRESOLVED
                unresolved_cause = (
                    EnumDodVerifyUnresolvedCause.DISPATCH_BUDGET_EXHAUSTED
                )

        # OMN-28340: unread gate bounds mean no check ran, whatever else was found.
        unread_bounds = [
            r
            for r in evidence_results
            if r.unverifiable_cause is EnumEvidenceUnverifiableCause.GATE_BOUNDS_UNREAD
        ]
        if unread_bounds:
            overall = EnumDodVerifyStatus.UNRESOLVED
            unresolved_cause = EnumDodVerifyUnresolvedCause.GATE_BOUNDS_UNREAD

        error_message: str | None = None
        if unresolved_cause is EnumDodVerifyUnresolvedCause.GATE_BOUNDS_UNREAD:
            error_message = (
                f"VERIFICATION_UNRESOLVED: {unresolved_cause.value} — "
                f"{unread_bounds[0].message}"
            )
        elif (
            unresolved_cause
            is EnumDodVerifyUnresolvedCause.DISPATCH_BUDGET_NOT_DECLARED
        ):
            error_message = (
                f"DISPATCH_BUDGET_NOT_DECLARED: {command.ticket_id} was refused "
                f"before any check ran: {START_BUDGET_ENV} is absent, malformed "
                "or not below the dispatch deadline. The overlay must declare "
                "the start-command budget (540 s); no default is assumed."
            )
        elif unresolved_cause is EnumDodVerifyUnresolvedCause.DISPATCH_BUDGET_EXHAUSTED:
            error_message = (
                f"DISPATCH_BUDGET_EXHAUSTED: {budget_checks_run} of "
                f"{len(executable_checks)} checks ran, {budget_checks_not_run} did "
                f"not, for {command.ticket_id}: the dispatch's wall-clock budget "
                f"({START_BUDGET_ENV}) was spent first. The checks that did not "
                "run are reported SKIPPED and are not counted as passed; this is "
                "not a verdict about the work. The closeout sweep, which has no "
                "dispatch deadline, verifies them."
            )
        elif unresolved_cause is EnumDodVerifyUnresolvedCause.TICKET_UNAVAILABLE and (
            criteria_check is None or not criteria_check.unavailable_reason
        ):
            error_message = (
                f"VERIFICATION_UNRESOLVED: {unresolved_cause.value} — "
                f"{ticket_read_faults[0].message}"
            )
        elif unresolved_cause is EnumDodVerifyUnresolvedCause.TICKET_UNAVAILABLE:
            error_message = (
                f"VERIFICATION_UNRESOLVED: {unresolved_cause.value} — the live "
                f"ticket {command.ticket_id} could not be read "
                f"({criteria_check.unavailable_reason if criteria_check else ''}), "
                "so the criteria its contract was accepted against cannot be "
                "compared with the criteria it carries now. This is a fact about "
                "the verifier's reach to the ticket, not a verdict about the work: "
                "no check verified under this run counts."
            )
        elif unresolved_cause is EnumDodVerifyUnresolvedCause.CHECK_RUN_READ_FAILED:
            error_message = (
                f"CHECK_RUN_READ_FAILED: the deciding merged PR's checks could "
                f"not be read ({lookup_failure_code}). No check conclusion was "
                "observed. Retry the read with bounded backoff; if it remains "
                "unreadable, repair the gateway configuration or check-run access. "
                "Closure stays blocked."
            )
        elif unresolved_cause is not None:
            # OMN-17022: a distinct, machine-checkable reason code, sitting
            # alongside CONTRACT_MISSING / NO_PROBATIVE_EVIDENCE /
            # EVIDENCE_UNVERIFIABLE. The remedy named here is a binding or a
            # credential — never "re-run it", which is what the untyped
            # RUN_ERROR_OR_TIMEOUT label invited for the whole held set.
            error_message = (
                f"VERIFICATION_UNRESOLVED: {unresolved_cause.value} — "
                f"0/{non_superseded_total} evidence checks for "
                f"{command.ticket_id} could be evaluated because the PR/repo "
                f"binding could not be resolved ({lookup_failure_code}). This "
                "is a resolution defect, not a verdict about the work: a retry "
                "reproduces it exactly. Bind REPO/PR_NUMBER, or name the "
                "owner/repo in the evidence item id per the autobind naming "
                "convention."
            )
        elif (
            criteria_drift_refused
            and criteria_check is not None
            and overall == EnumDodVerifyStatus.SKIPPED
        ):
            error_message = criteria_check.message(command.ticket_id)
        elif unproven_falsifier_ids:
            error_message = (
                f"AC_FALSIFIER_NOT_VERIFIED: {len(unproven_falsifier_ids)} of "
                f"{len(acceptance_summary.derived_item_ids) if acceptance_summary else 0} "
                f"acceptance-criterion falsifier check(s) for {command.ticket_id} "
                f"did not verify ({', '.join(unproven_falsifier_ids)}). The "
                "author declared these checks before the work existed; a "
                "criterion whose falsifier was not run is not proven."
            )
        elif self_acceptance_demotion:
            bindings = (
                acceptance_summary.self_accepted_bindings if acceptance_summary else ()
            )
            error_message = (
                f"AC_BINDING_SELF_ACCEPTED: {len(bindings)} acceptance-criterion "
                f"binding(s) for {command.ticket_id} were accepted by the lane "
                f"that authored them, or by no one ({', '.join(bindings)}). A binding is "
                "accepted by a second lane that re-runs the bound check, never "
                "by its author; until then the criterion is unproven."
            )
            if acceptance_summary is not None and acceptance_summary.retired_bindings:
                error_message += (
                    " Retired bindings (not counted): "
                    + "; ".join(acceptance_summary.retired_bindings)
                    + "."
                )
        elif unbound_demotion:
            unbound = (
                acceptance_summary.unbound_criteria
                if acceptance_summary is not None
                else ()
            )
            n = len(unbound)
            error_message = (
                f"NO_ACCEPTANCE_CHECKS: {command.ticket_id} declares {n} acceptance "
                f"{'criterion' if n == 1 else 'criteria'} that no dod_evidence item "
                f"binds through binds_ac ({', '.join(unbound)}). Bind each criterion "
                "to a check whose test fails without the change; an unbound "
                "criterion is unproven."
            )
        elif no_acceptance_demotion:
            declared = (
                acceptance_summary.declared_falsifier_count
                if acceptance_summary is not None
                else 0
            )
            error_message = (
                f"NO_ACCEPTANCE_CHECKS: {command.ticket_id} has "
                f"{'no accepted acceptance-criterion falsifier' if declared == 0 else f'{declared} accepted falsifier(s), none a runnable test selector'}"
                ", and no check in this run executed the claimed behavior. "
                "Every passing check is a PR-exists, grep or readback probe, "
                "which says the change landed and not that it does what the "
                "ticket asked. Write the ticket's criteria with falsifiers that "
                "name a test selector so they run as checks."
            )
        elif overall == EnumDodVerifyStatus.SKIPPED:
            # OMN-15380: surface a distinct, machine-checkable reason so callers
            # that only read ``error_message`` (e.g. RuntimeLocal._classify_result,
            # which treats a populated error_message as an unambiguous failure
            # signal) fail closed instead of silently succeeding on zero verified
            # checks. Missing/unresolvable contract gets its own reason code
            # because it is the highest-risk case: a ticket with no DoD contract
            # at all is exactly the one most likely to be a false-Done.
            if (
                len(checks) == 1
                and checks[0].evidence_id == "contract"
                and checks[0].status == EnumEvidenceCheckStatus.SKIPPED
            ):
                error_message = (
                    f"CONTRACT_MISSING: no DoD contract found for "
                    f"{command.ticket_id}; zero checks were verified"
                )
            elif verified == 0 and non_probative > 0:
                # OMN-15391: its own reason code, because the remedy is
                # specific and different from every other SKIP. The contract
                # is not missing and nothing was skipped — it declares checks
                # that all passed and none of which could have failed for a
                # product reason. The fix is to BIND a probative check, not to
                # re-run anything.
                error_message = (
                    f"NO_PROBATIVE_EVIDENCE: {non_probative}/"
                    f"{len(executable_checks)} "
                    f"evidence checks for {command.ticket_id} executed and "
                    "passed, but every one of them is exit-status-invariant "
                    "over the product change (PR-existence probes, or a "
                    "ticket-independent foreign suite) — they are provenance, "
                    "not proof, and none of them counts toward completion. "
                    "Zero checks proved anything about this ticket. Bind a "
                    "check whose exit status depends on the product change "
                    "(a content read at a pinned ref, or a test this ticket's "
                    "diff makes pass) before claiming completion."
                )
            elif unverifiable:
                # OMN-16788: distinct reason code so a caller (and a human
                # reading the receipt) can tell "we were not permitted to read
                # this" apart from "nothing verified". NO_CHECKS_VERIFIED
                # would additionally be a lie here whenever a sibling check did
                # verify. The causes are named so the remedy — a scope grant,
                # or adding a repo to the App installation — is legible without
                # re-running the sweep under instrumentation.
                #
                # Positioned to MIRROR the verdict precedence above: the
                # OMN-15391 non-probative arm is evaluated first there, so its
                # message must be reachable first here, or a run decided by
                # that arm would be reported under this one's reason code.
                causes = sorted(
                    {
                        r.unverifiable_cause.value
                        for r in unverifiable
                        if r.unverifiable_cause is not None
                    }
                )
                error_message = (
                    f"EVIDENCE_UNVERIFIABLE: {len(unverifiable)}/"
                    f"{non_superseded_total} evidence check(s) for "
                    f"{command.ticket_id} could not be evaluated "
                    f"({', '.join(causes)}); {verified} verified, {failed} "
                    f"failed. An unread check is not a passed check — no "
                    f"Done-flip on evidence the verifier could not reach."
                )
            else:
                error_message = (
                    f"NO_CHECKS_VERIFIED: 0/{len(executable_checks)} evidence checks "
                    f"verified for {command.ticket_id}"
                )

        if overall == EnumDodVerifyStatus.FAILED and error_message is None:
            failures = [
                f"{check.evidence_id}: "
                + (
                    check.failure.summary()
                    if check.failure is not None
                    else (check.message or "check failed")
                )
                for check in executable_checks
                if check.status == EnumEvidenceCheckStatus.FAILED
            ]
            error_message = "EVIDENCE_CHECK_FAILED: " + " | ".join(failures)

        if (
            criteria_drift_refused
            and criteria_check is not None
            and overall in (EnumDodVerifyStatus.FAILED, EnumDodVerifyStatus.UNRESOLVED)
        ):
            error_message = (
                f"{criteria_check.message(command.ticket_id)} | {error_message}"
                if error_message
                else criteria_check.message(command.ticket_id)
            )

        # Built before the state: nothing may branch once the verdict is
        # constructed (test_omn18901 asserts the return is unconditional).
        contract_sha = contract_subject.commit_sha if contract_subject else None
        # OMN-26725: a multi-contract ticket's aggregate subject is UNBOUND, so
        # its receipts are one per governing contract, over that contract's own
        # results under their unprefixed item ids.
        per_contract = [
            receipt
            for subject, group in contract_groups
            if (
                receipt := receipt_from_results(
                    ticket_id=command.ticket_id,
                    contract_sha=subject.commit_sha,
                    run_id=str(command.correlation_id),
                    results=group,
                    execution_audience=execution_audience,
                )
            )
            is not None
        ]
        local_done_gate_receipt = receipt_from_results(
            ticket_id=command.ticket_id,
            contract_sha=contract_sha,
            run_id=str(command.correlation_id),
            results=checks,
            execution_audience=execution_audience,
        )

        state = ModelDodVerifyState(
            correlation_id=command.correlation_id,
            ticket_id=command.ticket_id,
            status=overall,
            dry_run=command.dry_run,
            delegation_correlation_id=command.delegation_correlation_id,
            goal_id=command.goal_id,
            parent_goal_id=command.parent_goal_id,
            level=command.level,
            contract_revision=command.contract_revision,
            contract_source=(
                contract_subject.source if contract_subject is not None else None
            ),
            contract_repository=(
                contract_subject.repository if contract_subject is not None else None
            ),
            contract_commit_sha=(
                contract_subject.commit_sha if contract_subject is not None else None
            ),
            contract_repo_path=(
                contract_subject.repo_path if contract_subject is not None else None
            ),
            started_at=started_at,
            completed_at=datetime.now(tz=UTC),
            checks=checks,
            total_checks=non_superseded_total,
            verified_count=verified,
            failed_count=failed,
            skipped_count=skipped,
            error_message=error_message,
            superseded_count=superseded,
            budget_checks_run=budget_checks_run,
            budget_checks_not_run=budget_checks_not_run,
            dispatch_budget_s=run_budget_s,
            non_probative_count=non_probative,
            behavior_proving_count=behavior_proving,
            readback_proving_count=readback_proving,
            unbindable_overlay_count=unbindable_overlays,
            acceptance_basis=acceptance_basis,
            acceptance_declared_falsifier_count=(
                acceptance_summary.declared_falsifier_count if acceptance_summary else 0
            ),
            acceptance_runnable_falsifier_count=(
                acceptance_summary.runnable_count if acceptance_summary else 0
            ),
            acceptance_unrunnable_labels=(
                acceptance_summary.unrunnable_labels if acceptance_summary else ()
            ),
            acceptance_self_accepted_bindings=(
                acceptance_summary.self_accepted_bindings if acceptance_summary else ()
            ),
            acceptance_retired_bindings=(
                acceptance_summary.retired_bindings if acceptance_summary else ()
            ),
            acceptance_refused_retirements=(
                acceptance_summary.refused_retirements if acceptance_summary else ()
            ),
            acceptance_unbound_criteria=(
                acceptance_summary.unbound_criteria if acceptance_summary else ()
            ),
            criterion_results=resolve_criterion_results(
                acceptance_summary.declared_criteria if acceptance_summary else (),
                checks,
                # Without the second read nothing says the criteria are unchanged.
                drift_refused=criteria_drift_refused or second_read_skipped,
            ),
            criteria_revision=(
                criteria_check.criteria_revision if criteria_check else None
            ),
            criteria_drift=criteria_check.drift if criteria_check else (),
            criteria_amendment=(criteria_check.amendment if criteria_check else None),
            criteria_delegated=bool(criteria_check and criteria_check.delegated),
            unresolved_cause=unresolved_cause,
            local_done_gate_receipt=local_done_gate_receipt,
            local_done_gate_receipts=tuple(per_contract),
        )

        keep_verdict(command, state, caller_supplied_evidence=caller_supplied_evidence)
        return state

    def run_verification(
        self,
        command: ModelDodVerifyStartCommand,
        evidence_results: list[ModelEvidenceCheckResult] | None = None,
    ) -> tuple[ModelDodVerifyState, ModelDodVerifyCompletedEvent]:
        """Run a complete verification and return state + completion event.

        Convenience wrapper used by tests and event-bus consumers that need
        the completed event alongside the state.

        OMN-18901: the run window comes off the state, which now owns it.
        This wrapper used to read the clock itself and hand its own
        ``started_at`` down, so the pair one verification produced disagreed
        about when that verification began.
        """
        state = self._handle_typed(command, evidence_results)
        completed = self.make_completed_event(state)
        self._publish_local_verdict(command, completed)
        return state, completed

    def _publish_local_verdict(
        self,
        command: ModelDodVerifyStartCommand,
        completed: ModelDodVerifyCompletedEvent,
    ) -> None:
        """OMN-26729: put a local_done_gate verdict that carries a receipt on the bus.

        A hosted or dry run publishes nothing, and a verdict with no receipt has
        nothing for the receipt store. The topic is the one this node's contract declares.
        """
        if self._verdict_publisher is None or (
            command.dry_run
            or command.execution_audience
            is not EnumDodVerifyExecutionAudience.LOCAL_DONE_GATE
            or not (
                completed.local_done_gate_receipt is not None
                or completed.local_done_gate_receipts
            )
        ):
            return
        contract = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
        topic = str(contract["event_bus"]["publish_topics"][0])
        if self._verdict_publisher.publish(
            topic=topic,
            event_type=_VERDICT_EVENT_TYPE,
            payload=completed.model_dump(mode="json"),
            event_id=str(completed.correlation_id),
            correlation_id=str(completed.correlation_id),
        ):
            sys.stderr.write(f"verdict published on {topic}\n")

    def make_completed_event(
        self,
        state: ModelDodVerifyState,
    ) -> ModelDodVerifyCompletedEvent:
        """Create a completion event from the final state.

        OMN-18901: the run window is read off the state rather than re-read
        from the clock, so the event and the state a single run produces
        cannot disagree about when that run happened. There is no parameter
        for a caller's own start time: a second source for the window is how
        the pair came to disagree in the first place.
        """
        return ModelDodVerifyCompletedEvent(
            correlation_id=state.correlation_id,
            ticket_id=state.ticket_id,
            status=state.status,
            delegation_correlation_id=state.delegation_correlation_id,
            goal_id=state.goal_id,
            parent_goal_id=state.parent_goal_id,
            level=state.level,
            contract_revision=state.contract_revision,
            contract_source=state.contract_source,
            contract_repository=state.contract_repository,
            contract_commit_sha=state.contract_commit_sha,
            contract_repo_path=state.contract_repo_path,
            started_at=state.started_at,
            completed_at=state.completed_at,
            # OMN-28224: ``test_commands`` is read from the state document the
            # CLI prints; the event keeps the shape its consumers validate.
            checks=[
                c.model_copy(update={"test_commands": ()}) if c.test_commands else c
                for c in state.checks
            ],
            total_checks=state.total_checks,
            verified_count=state.verified_count,
            failed_count=state.failed_count,
            skipped_count=state.skipped_count,
            superseded_count=state.superseded_count,
            budget_checks_run=state.budget_checks_run,
            budget_checks_not_run=state.budget_checks_not_run,
            non_probative_count=state.non_probative_count,
            behavior_proving_count=state.behavior_proving_count,
            readback_proving_count=state.readback_proving_count,
            unbindable_overlay_count=state.unbindable_overlay_count,
            acceptance_basis=state.acceptance_basis,
            acceptance_declared_falsifier_count=(
                state.acceptance_declared_falsifier_count
            ),
            acceptance_runnable_falsifier_count=(
                state.acceptance_runnable_falsifier_count
            ),
            acceptance_unrunnable_labels=state.acceptance_unrunnable_labels,
            dry_run=state.dry_run,
            acceptance_self_accepted_bindings=state.acceptance_self_accepted_bindings,
            acceptance_retired_bindings=state.acceptance_retired_bindings,
            acceptance_refused_retirements=state.acceptance_refused_retirements,
            acceptance_unbound_criteria=state.acceptance_unbound_criteria,
            criterion_results=state.criterion_results,
            criteria_revision=state.criteria_revision,
            criteria_drift=state.criteria_drift,
            criteria_amendment=state.criteria_amendment,
            criteria_delegated=state.criteria_delegated,
            error_message=state.error_message,
            unresolved_cause=state.unresolved_cause,
            local_done_gate_receipt=state.local_done_gate_receipt,
            local_done_gate_receipts=state.local_done_gate_receipts,
        )

    def serialize_completed(self, event: ModelDodVerifyCompletedEvent) -> bytes:
        """Serialize a completed event to bytes."""
        return json.dumps(event.model_dump(mode="json")).encode()


__all__: list[str] = ["HandlerDodVerify"]
