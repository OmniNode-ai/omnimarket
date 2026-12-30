# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Start one lab lane: the node's handler over the orchestration core (OMN-22848).

``handle(request) -> result`` runs the whole sequence with the collaborators the handler was
built with. ``build_real`` wires the real backends from the overlay: the ssh transport, the
ledger append effect over the ledger writer command and the ledger file, the receipt file.
"""

from __future__ import annotations

import argparse
import socket
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from omnibase_spi.contracts.services import (
    ModelLaneHostPoolRequest,
    ModelLaneHostRef,
    ModelLanePluginTree,
)
from omnibase_spi.protocols.lane import ProtocolLaneHostPool

from omnimarket.models.engine_login import (
    ModelEngineLoginPool,
)
from omnimarket.models.remote_lane_placement.model_remote_lane_placement import (
    EnumRemoteLaneOutcome,
    ModelRemoteLaneHostReading,
    ModelRemoteLanePlacementRequest,
)
from omnimarket.models.work_ledger_append.model_work_ledger_append import (
    EnumWorkLedgerAppendStatus,
)
from omnimarket.nodes.node_claude_token_pool_effect.handlers.handler_pool_steering import (
    lane_start_steer,
)
from omnimarket.nodes.node_lane_guard_unit_effect.lane_guard_host_source import (
    lane_guard_host_source,
)
from omnimarket.nodes.node_remote_lane_start_effect.adapters.adapter_ssh_transport import (
    ProtocolHostCommandRunner,
    SshLaneHostTransport,
)
from omnimarket.nodes.node_remote_lane_start_effect.handlers.handler_remote_lane_start_effect import (
    HandlerRemoteLaneStartEffect,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.handlers.adapter_host_availability import (
    HostAvailability,
    HostTableUnreadableError,
    lab_host_table_unavailable,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.models.model_remote_lane_assignment import (
    ASSIGNMENT_REFUSED_LINE,
    CLAIM_CONFLICT_PHRASE,
    EnumClaimReading,
    EnumCloseReading,
    EnumStartRefusalField,
    ModelStartAssignment,
    ModelStartJudgement,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.models.model_remote_lane_start import (
    EXIT_CODES,
    EnumRemoteLaneStartOutcome,
    LaneHostPoolUnreadableError,
    ModelRemoteLaneStartReceipt,
    ModelRemoteLaneStartRequest,
    ModelRemoteLaneStartResult,
    ModelRemoteLaneStartSettings,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.orchestration.core import (
    CLAIM_NAMESPACE,
    DEFAULT_ASSIGNMENT_RULES,
    FileReceiptSink,
    RemoteLaneStartOrchestrator,
    claim_request_id,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.protocols.protocol_remote_lane_assignment import (
    ProtocolRemoteLaneAssignment,
)
from omnimarket.nodes.node_work_ledger_append_effect.local_serve import (
    local_serve_handler,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols.local_ledger_append_command import (
    LocalLedgerAppendCommand,
    LocalLedgerFile,
)


def close_request_id(run_id: str) -> uuid.UUID:
    """The request id of an assigned run's closing row, the one ``_write_close`` derives."""
    return uuid.uuid5(CLAIM_NAMESPACE, f"lane-close:{run_id}")


def claim_checkout(
    run: RemoteLaneStartOrchestrator,
    request: ModelRemoteLaneStartRequest,
    claim: dict[str, list[str]] | None,
) -> str | None:
    """The checkout word for this start's claim as the ledger holds it; None is a conflict."""
    return run.rules.prelaunch_checkout_word(
        claim is not None,
        tuple(claim.get("worktree", ())) if claim is not None else (),
        run.checkout_value(request),
    )


def read_close(
    run: RemoteLaneStartOrchestrator,
    ledger: str,
    request: ModelRemoteLaneStartRequest,
    claim: dict[str, list[str]],
    checkout_word: str,
) -> EnumCloseReading:
    """The one match of a closing row, for the pass that wrote it and for every replay."""
    hosts = claim.get("host", [])
    if len(hosts) != 1:
        return EnumCloseReading.NOT_DECIDABLE
    stamp = claim["stamp"][0]
    return run.rules.closing_row_reading(
        ledger,
        str(claim_request_id(request.lane, request.attempt)),
        request.lane,
        request.run_id,
        stamp,
        {
            "req": str(close_request_id(request.run_id)),
            "lane": request.lane,
            "ticket": request.ticket,
            "run": request.run_id,
            "host": hosts[0],
            "closes-CLAIM": stamp,
            "outcome": "failed",
        },
        checkout_word,
    )


def answer_claim(
    run: RemoteLaneStartOrchestrator,
    request: ModelRemoteLaneStartRequest,
    receipt: ModelRemoteLaneStartReceipt,
    reading: EnumClaimReading,
    refused: str | None = None,
) -> ModelRemoteLaneStartResult:
    """Answer a start whose attempt the ledger may already hold. Nothing is appended, started or concluded.

    An unassigned start answers as it always did. An assigned one is final only when the ledger shows exactly this
    claim's failed closing row, or when the ledger holds no claim and refused this start's own.
    """
    req_id = claim_request_id(request.lane, request.attempt)
    receipt.claim_request_id = str(req_id)
    durable = True
    if reading is EnumClaimReading.ALREADY:
        outcome = EnumRemoteLaneStartOutcome.ALREADY_CLAIMED
        line = f"REMOTE-LANE-ALREADY-CLAIMED lane={receipt.lane} req={req_id}: the ledger holds this attempt's CLAIM"
        if run.identity is not None:
            state = EnumCloseReading.NOT_DECIDABLE
            ledger = run.read_ledger()
            claim = (
                run.rules.verified_claim(
                    ledger, request, str(req_id), run.identity, run.rules
                )
                if ledger is not None
                else None
            )
            word = claim_checkout(run, request, claim)
            if ledger is not None and claim is not None and word is not None:
                receipt.host = next(iter(claim.get("host", [])), None)
                state = read_close(run, ledger, request, claim, word)
            durable = state is EnumCloseReading.SETTLED
            line = f"{line}; {state.value}, close id {close_request_id(request.run_id)}"
    else:
        outcome = EnumRemoteLaneStartOutcome.CLAIM_REFUSED
        receipt.error = (
            refused
            if refused and reading is EnumClaimReading.ABSENT
            else CLAIM_CONFLICT_PHRASE
        )
        line = f"REMOTE-LANE-LEDGER-REFUSED lane={receipt.lane} kind=CLAIM: {receipt.error}"
        if run.identity is not None and reading is EnumClaimReading.CONFLICT:
            durable = False
            line = f"{line}; {EnumCloseReading.NOT_DECIDABLE.value}"
    run.say(line)
    run.record_state(receipt, outcome.value)
    return run.result(outcome, receipt, durable=durable)


def close_unlaunched(
    run: RemoteLaneStartOrchestrator,
    request: ModelRemoteLaneStartRequest,
    receipt: ModelRemoteLaneStartReceipt,
    claim_row: str,
    reason: str,
) -> ModelRemoteLaneStartResult:
    """Close an assigned claim that failed before the launch; the host holds nothing to clean up.

    The claim is proven from the ledger before the closing row is written, and only the row read back from the
    ledger makes the close durable, whatever the append answered.
    """
    assert receipt.host is not None
    assert run.identity is not None
    outcome = EnumRemoteLaneStartOutcome.START_FAILED
    req_id = claim_request_id(request.lane, request.attempt)
    ledger = run.read_ledger()
    claim = None
    if ledger is not None and receipt.claim_request_id == str(req_id):
        claim = run.rules.verified_claim(
            ledger, request, str(req_id), run.identity, run.rules
        )
    written = [cell.strip() for cell in claim_row.split("|")]
    if claim is not None and not (
        written[0] == claim["stamp"][0]
        and f"assignment={run.identity}" in written
        and claim.get("host") == [receipt.host]
    ):
        claim = None
    word = claim_checkout(run, request, claim)
    run.say(f"REMOTE-LANE-START-FAILED lane={request.lane}: {reason}")
    if ledger is None or claim is None or word is None:
        run.record_state(
            receipt,
            outcome.value,
            outcome="failed",
            error=f"{reason}; the ledger does not prove this claim",
            final=False,
        )
        return run.result(outcome, receipt, durable=False)
    cells = [
        *run.head_cells(request, receipt.host),
        f"actor={request.engine}:{request.model}:remote-lane",
        f"model={request.engine}-{request.model}",
        "friction=none",
        f"closes-CLAIM={claim['stamp'][0]}",
        "outcome=failed",
        "delegated=0 delegation_reason=not-attempted:unknown",
        *([word] if word else []),
    ]
    row = None
    problem = "the closing row was not read back"
    if read_close(run, ledger, request, claim, word) is EnumCloseReading.NOT_SETTLED:
        try:
            answer = run.append_row(
                request, close_request_id(request.run_id), "TERMINAL", cells, reason
            )
        except (OSError, ValueError):
            problem = "closing row unconfirmed"
        else:
            if isinstance(answer, EnumStartRefusalField):
                problem = "invalid closing row"
            else:
                row, appended = answer
                if appended.status is not EnumWorkLedgerAppendStatus.ACCEPTED:
                    problem = f"close not persisted (TERMINAL rc={appended.exit_code}): {appended.message[-400:]}"
    after = run.read_ledger()
    durable = (
        after is not None
        and read_close(run, after, request, claim, word) is EnumCloseReading.SETTLED
    )
    if not durable:
        run.say(
            f"REMOTE-LANE-LEDGER-REFUSED lane={request.lane} kind=TERMINAL: {problem}"
        )
    run.record_state(
        receipt,
        outcome.value,
        outcome="failed",
        close_row=row,
        error=reason if durable else problem,
        final=durable,
    )
    return run.result(outcome, receipt, durable=durable)


class HandlerRemoteLaneStart:
    """Run the lane start sequence for one request."""

    def __init__(
        self,
        build: Callable[[ModelRemoteLaneStartRequest], RemoteLaneStartOrchestrator]
        | None = None,
    ) -> None:
        self._build = build

    @property
    def handler_type(self) -> Literal["NODE_HANDLER"]:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> Literal["ORCHESTRATOR"]:
        return "ORCHESTRATOR"

    def handle(
        self, request: ModelRemoteLaneStartRequest
    ) -> ModelRemoteLaneStartResult:
        if self._build is None:
            raise RuntimeError(
                "remote-lane start handler has no collaborators; build it with build_real"
            )
        return self.start(self._build, request)

    @staticmethod
    def start(
        build: Callable[[ModelRemoteLaneStartRequest], RemoteLaneStartOrchestrator],
        request: ModelRemoteLaneStartRequest,
        rules: ProtocolRemoteLaneAssignment = DEFAULT_ASSIGNMENT_RULES,
    ) -> ModelRemoteLaneStartResult:
        """Validate and claim once, then give only the accepted run to the launcher."""
        receipt = ModelRemoteLaneStartReceipt(
            lane=request.lane,
            run_id=request.run_id,
            key=request.key,
            ticket=request.ticket,
            state="new",
        )
        run: RemoteLaneStartOrchestrator | None = None

        def refuse(field: EnumStartRefusalField) -> ModelRemoteLaneStartResult:
            outcome = EnumRemoteLaneStartOutcome.ASSIGNMENT_REFUSED
            line = f"{ASSIGNMENT_REFUSED_LINE} lane={receipt.lane} field={field.value}"
            if run is not None:
                run.say(line)
            receipt.state = receipt.status = outcome.value
            receipt.final = True
            return ModelRemoteLaneStartResult(
                outcome=outcome,
                exit_code=EXIT_CODES[outcome],
                refused_field=field.value,
                host=receipt.host,
                lines=run.lines if run is not None else (line,),
                receipt=receipt,
            )

        assignment = request.assignment
        # The real factory reads the guard and login configuration.
        if assignment is None and rules.run_id_is_reserved(request.run_id):
            return refuse(EnumStartRefusalField.ASSIGNMENT)
        run = build(request)
        run.begin(request)
        if assignment is not None and run.settings.start_mode != "observe":
            held = run.read_claim(
                request, claim_request_id(request.lane, request.attempt)
            )
            if held is not EnumClaimReading.ABSENT:
                return answer_claim(run, request, receipt, held)
        judgement = None
        assigned_argv = None
        if assignment is not None:
            assert run.identity is not None
            if request.run_id != run.rules.assigned_run_id(request.lane, run.identity):
                return refuse(EnumStartRefusalField.ASSIGNMENT)
            judgement = ModelStartJudgement(
                run=assignment.run,
                real=run.rules.start_facts(
                    lane=request.lane,
                    owner=request.owner,
                    repo=request.repo,
                    sha=request.sha,
                    ticket=request.ticket,
                    brief=request.brief,
                    attempt=request.attempt,
                    engine_argv=run.settings.engine_argv,
                ),
                now=run.started_at,
                lease_ends_at=assignment.lease_ends_at,
            )
            field = run.judge(judgement).refused_field
            if field is not None:
                return refuse(field)
            assigned_argv = run.engine_argv(request, request.brief)

        # (1) Refuse early: nothing read, nothing written.
        if (
            request.engine not in run.settings.supported_engines
            or request.placement not in run.settings.supported_placements
        ):
            run.say(
                f"REMOTE-LANE-UNSUPPORTED-SHAPE lane={request.lane} engine={request.engine} "
                f"placement={request.placement}: the node runs {list(run.settings.supported_engines)} on "
                f"{list(run.settings.supported_placements)}; the script keeps every other shape"
            )
            receipt.state = EnumRemoteLaneStartOutcome.UNSUPPORTED_SHAPE.value
            return run.result(EnumRemoteLaneStartOutcome.UNSUPPORTED_SHAPE, receipt)

        if request.repo and not request.sha:
            # A repository without a revision has no checkout to prepare: refuse it here rather than
            # claim the lane and start the engine in the generic run directory.
            run.say(
                f"REMOTE-LANE-UNSUPPORTED-SHAPE lane={request.lane} repo={request.repo} without a sha: "
                f"a repository request names the revision to check out"
            )
            receipt.state = EnumRemoteLaneStartOutcome.UNSUPPORTED_SHAPE.value
            return run.result(EnumRemoteLaneStartOutcome.UNSUPPORTED_SHAPE, receipt)

        # (2) Place.
        # The placement node's engine id is the host login a lane needs: <engine>_<model>.
        host_engine = f"{request.engine}_{request.model}"
        try:
            snapshot = run.host_pool.read_pool(
                ModelLaneHostPoolRequest(
                    engine=host_engine,
                    pinned_host=request.pinned_host,
                    lane=request.lane,
                )
            )
        except (LaneHostPoolUnreadableError, OSError, ValueError) as exc:
            # A pool that cannot be read is not an empty pool and not a full one: refuse before any claim, with the reason.
            run.say(
                f"REMOTE-LANE-POOL-UNREADABLE lane={request.lane} engine={host_engine}: {exc}"
            )
            receipt.state = EnumRemoteLaneStartOutcome.POOL_UNREADABLE.value
            return run.result(EnumRemoteLaneStartOutcome.POOL_UNREADABLE, receipt)
        targets = {r.name: r for r in snapshot.readings}
        try:
            out_of_service = dict(run.availability()) if run.availability else {}
        except HostTableUnreadableError as exc:
            # No table, no judgement: the start is refused, never placed as if every host were in (OMN-22847).
            run.say(
                f"REMOTE-LANE-NO-HOST lane={request.lane} engine={host_engine} outcome=host-table-unreadable: {exc}"
            )
            receipt.state = EnumRemoteLaneStartOutcome.NO_HOST.value
            return run.result(EnumRemoteLaneStartOutcome.NO_HOST, receipt)
        draining = run.read_draining()
        if draining is None:
            # A drain state that cannot be read is not an empty one: the start is refused,
            # never placed as if no host were draining (OMN-24489).
            run.say(
                f"REMOTE-LANE-NO-HOST lane={request.lane} engine={host_engine} outcome=drain-state-unreadable: {run.drain_read_error}"
            )
            receipt.state = EnumRemoteLaneStartOutcome.NO_HOST.value
            return run.result(EnumRemoteLaneStartOutcome.NO_HOST, receipt)
        decision = run.placement.handle(
            ModelRemoteLanePlacementRequest(
                engine=host_engine,
                pinned_host=request.pinned_host,
                repair_target=request.repair_target,
                limited_hosts=snapshot.limited_hosts,
                codex_limited_hosts=snapshot.codex_limited_hosts,
                auth_expired_hosts=snapshot.auth_expired_hosts,
                draining_hosts=draining,
                readings=tuple(
                    ModelRemoteLaneHostReading.model_validate(
                        {
                            **r.model_dump(exclude={"target"}),
                            **(
                                {"ssh_reach": request.host_ssh_reach[r.name]}
                                if r.name in request.host_ssh_reach
                                else {}
                            ),
                            # A host the lab host table marks out keeps its own refusal first; else the table's.
                            **(
                                {
                                    "lane_admission_refusal": r.lane_admission_refusal
                                    or f"unavailable in the host table: {out_of_service[r.name]}"
                                }
                                if r.name in out_of_service
                                else {}
                            ),
                        },
                        strict=False,
                    )
                    for r in snapshot.readings
                ),
                escalation_reason=request.escalation_reason,
            )
        )
        if decision.outcome != EnumRemoteLaneOutcome.ADMITTED or decision.host is None:
            why = (
                ", ".join(f"{v.host}: {v.reason}" for v in decision.verdicts)
                or "no reading"
            )
            run.say(
                f"REMOTE-LANE-NO-HOST lane={request.lane} engine={host_engine} outcome={decision.outcome.value}: {why}"
            )
            receipt.state = EnumRemoteLaneStartOutcome.NO_HOST.value
            return run.result(EnumRemoteLaneStartOutcome.NO_HOST, receipt)
        reading = targets[decision.host]
        host_ref = ModelLaneHostRef(
            name=reading.name, target=reading.target, local=reading.local
        )
        receipt.host = host_ref.name
        run.say(
            f"placed lane={request.lane} host={host_ref.name} ({host_ref.target or 'launching host'})"
        )

        observe = run.settings.start_mode == "observe"
        if judgement is not None:
            placed = judgement.model_copy(
                update={
                    "host": host_ref.name,
                    "now": judgement.now if observe else run.now(),
                }
            )
            field = run.judge(placed).refused_field
            if field is not None:
                return refuse(field)

        req_id = claim_request_id(request.lane, request.attempt)
        claim_cells = run.claim_cells(request, host_ref.name)
        claim_text = run.settings.claim_text.format(
            host=host_ref.name, lane=request.lane
        )
        if (
            assignment is not None
            and run.ledger_row(
                request,
                req_id,
                "CLAIM",
                claim_cells,
                claim_text,
                run.started_at.isoformat(),
            )
            is None
        ):
            return refuse(EnumStartRefusalField.ASSIGNMENT)
        if observe:
            return run.observe(
                request, receipt, host_ref, decision.verdicts, claim_cells
            )

        # (3) Claim. Every non-acceptance takes the same readback path.
        stored_claim = run.read_claim(request, req_id)
        if stored_claim is not EnumClaimReading.ABSENT:
            return answer_claim(run, request, receipt, stored_claim)
        login_cells = run.login_cells(host_ref, receipt)
        if run.login_refusal:
            run.say(
                f"REMOTE-LANE-LOGIN-REFUSED lane={request.lane} host={host_ref.name} refusal={run.login_refusal}: "
                "the token pool refused this start; nothing was claimed and no engine was started"
            )
            receipt.state = EnumRemoteLaneStartOutcome.LOGIN_REFUSED.value
            return run.result(EnumRemoteLaneStartOutcome.LOGIN_REFUSED, receipt)
        try:
            answer = run.append_row(
                request, req_id, "CLAIM", [*claim_cells, *login_cells], claim_text
            )
        except (OSError, ValueError):
            if assignment is None:
                raise
            return answer_claim(run, request, receipt, run.read_claim(request, req_id))
        if isinstance(answer, EnumStartRefusalField):
            return refuse(answer)
        claim_row, appended = answer
        receipt.claim_request_id = str(req_id)
        if assignment is not None:
            if appended.status is not EnumWorkLedgerAppendStatus.ACCEPTED:
                return answer_claim(
                    run,
                    request,
                    receipt,
                    run.read_claim(request, req_id),
                    appended.message,
                )
            # Acceptance consumes the lease. No later operation rechecks it.
            assert assignment.lease_ends_at is not None
            expired = run.rules.lease_is_over(run.now(), assignment.lease_ends_at)
            receipt.claim_row = claim_row
            if not run.reserve_receipt(receipt):
                return close_unlaunched(
                    run, request, receipt, claim_row, "receipt creation failed"
                )
            if expired:
                return close_unlaunched(
                    run,
                    request,
                    receipt,
                    claim_row,
                    "lease expired at claim acceptance",
                )
        if appended.status is EnumWorkLedgerAppendStatus.DUPLICATE:
            run.say(
                f"REMOTE-LANE-ALREADY-CLAIMED lane={request.lane} req={req_id}: {appended.message}"
            )
            run.record_state(receipt, EnumRemoteLaneStartOutcome.ALREADY_CLAIMED.value)
            return run.result(EnumRemoteLaneStartOutcome.ALREADY_CLAIMED, receipt)
        if appended.status is not EnumWorkLedgerAppendStatus.ACCEPTED:
            run.say(
                f"REMOTE-LANE-LEDGER-REFUSED lane={request.lane} kind=CLAIM rc={appended.exit_code}: {appended.message[-300:]}"
            )
            run.record_state(
                receipt,
                EnumRemoteLaneStartOutcome.CLAIM_REFUSED.value,
                error=appended.message[-500:],
            )
            return run.result(EnumRemoteLaneStartOutcome.CLAIM_REFUSED, receipt)
        run.say(
            f"CLAIM {claim_row.split(' | ', 1)[0]} lane={request.lane} host={host_ref.name}"
        )
        run.record_state(receipt, "claimed", claim_row=claim_row)
        if run.receipt_write_failed:
            return close_unlaunched(
                run, request, receipt, claim_row, "receipt update failed"
            )
        return run.launch(request, receipt, host_ref, claim_row, assigned_argv)


def parse_options(
    words: list[str], expand: Callable[[str], str]
) -> tuple[argparse.Namespace, bool]:
    """Choose the required fields by presence of the flag, even for a null value."""
    assigned = any(word.partition("=")[0] == "--assignment" for word in words)
    return argument_parser(expand, assigned=assigned).parse_args(words), assigned


def argument_parser(
    expand: Callable[[str], str], *, assigned: bool
) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="node_remote_lane_start_orchestrator", exit_on_error=not assigned
    )
    p.add_argument("--overlay", required=not assigned, type=expand)
    p.add_argument(
        "--ledger",
        required=not assigned,
        type=expand,
        help="the rolling ledger the CLAIM and TERMINAL go to (no default)",
    )
    p.add_argument("--pool-snapshot", required=not assigned, type=expand)
    p.add_argument("--lane", required=not assigned)
    p.add_argument("--key", help="the fill's key; no key writes no key= cell")
    p.add_argument("--ticket", required=not assigned)
    p.add_argument("--model", required=not assigned)
    p.add_argument("--brief", required=not assigned, type=expand)
    p.add_argument("--run-id", required=not assigned)
    if assigned:
        p.add_argument("--attempt")
        p.add_argument("--assignment", action="append", metavar="JSON")
    else:
        p.add_argument("--attempt", type=int, default=1)
    p.add_argument("--engine", default="claude")
    p.add_argument("--placement", default="lab")
    p.add_argument("--parent")
    p.add_argument("--pinned-host")
    p.add_argument(
        "--repair-target",
        help="the host this lane repairs: the lane runs on another host that reached it over ssh (OMN-23389)",
    )
    p.add_argument(
        "--ssh-reach-file",
        help="JSON {host: [hosts it reached over ssh]} read beside the pool snapshot; a host absent from it takes no repair lane",
    )
    p.add_argument("--escalation-reason")
    p.add_argument("--repo")
    p.add_argument("--owner")
    p.add_argument("--sha")
    p.add_argument(
        "--plugin-tree",
        action="append",
        default=[],
        metavar="NAME:DIGEST:ARCHIVE",
        help="a plugin tree to ship to the host: its name, the digest naming the installed copy and its archive on this host; repeat per tree",
    )
    p.add_argument(
        "--timeout-min",
        type=int,
        help="the lane's runtime limit; the CLAIM's est hours follow it",
    )
    return p


def plugin_tree(spec: str) -> ModelLanePluginTree:
    """One ``--plugin-tree NAME:DIGEST:ARCHIVE`` value; the archive path may itself hold colons."""
    name, digest, archive = [*spec.split(":", 2), "", ""][:3]
    return ModelLanePluginTree(name=name, source_digest=digest, archive_path=archive)


def command_request(
    args: argparse.Namespace,
    assignment: ModelStartAssignment | None,
    brief: str,
    host_ssh_reach: dict[str, tuple[str, ...]],
) -> ModelRemoteLaneStartRequest:
    """Map only values supplied at the command boundary onto the typed start."""
    return ModelRemoteLaneStartRequest(
        lane=args.lane,
        key=args.key,
        ticket=args.ticket,
        parent=args.parent,
        engine=args.engine,
        placement=args.placement,
        model=args.model,
        ledger_path=args.ledger,
        brief=brief,
        run_id=args.run_id,
        attempt=args.attempt,
        pinned_host=args.pinned_host,
        repair_target=args.repair_target,
        host_ssh_reach=host_ssh_reach,
        escalation_reason=args.escalation_reason,
        repo=args.repo,
        owner=args.owner,
        sha=args.sha,
        timeout_min=args.timeout_min,
        plugin_trees=tuple(plugin_tree(spec) for spec in args.plugin_tree),
        **({"assignment": assignment} if assignment is not None else {}),
    )


def build_real(
    settings: ModelRemoteLaneStartSettings,
    host_pool: ProtocolLaneHostPool,
    *,
    stop_requested: Callable[[], bool],
    sleep: Callable[[float], None],
    echo: Callable[[str], None] = print,
    host_availability: HostAvailability = lab_host_table_unavailable,
    draining_hosts: Callable[[], tuple[str, ...]] | None = None,
    host_runner: ProtocolHostCommandRunner | None = None,
) -> HandlerRemoteLaneStart:
    """The real-backend wiring; every value comes from the overlay or the request.

    ``host_availability`` reads which hosts the lab host table keeps out of placement (the real table by default; a
    test names its own). ``draining_hosts`` names hosts the caller knows are draining; without it the drain mark is read from
    each host's capacity advertisement through the pool snapshot, at placement and again before the engine starts. ``host_runner`` is the command runner under the ssh transport (the real
    subprocess runner by default; a test injects a spy to read that ``start_mode: observe`` never reaches it).
    """

    def build(request: ModelRemoteLaneStartRequest) -> RemoteLaneStartOrchestrator:
        ledger_file = LocalLedgerFile(Path(request.ledger_path))
        # The check-then-append step runs under a flock beside the ledger, so two leaders
        # (processes) for one lane and attempt cannot both be told ACCEPTED for the CLAIM.
        ledger = local_serve_handler(
            LocalLedgerAppendCommand(
                [*settings.ledger_append_argv, request.ledger_path],
                write_via=settings.ledger_write_via,
            ),
            Path(request.ledger_path),
            socket.gethostname().split(".", 1)[0],
            [settings.ledger_writer_principal],
            None,
        )
        transport = SshLaneHostTransport(
            ssh_argv=settings.ssh_argv,
            host_run_root=settings.host_run_root,
            call_timeout_seconds=settings.host_call_timeout_seconds,
            detach_argv=settings.detach_argv,
            path_prefix=settings.host_path_prefix,
            registry_root_candidates=settings.registry_root_candidates,
            registry_marker=settings.registry_marker,
            closeout_tool_repo=settings.closeout_tool_repo,
            closeout_ledger_env=settings.closeout_ledger_env,
            closeout_registry_env=settings.closeout_registry_env,
            plugin_store=settings.plugin_store,
            runner=host_runner,
            runtime_config_text=settings.provisioning.runtime_config_text,
            runtime_config_target=settings.provisioning.runtime_config_target,
            ledger_write_via=settings.ledger_write_via,
            guard_host_source=lane_guard_host_source(),
            login_pool=ModelEngineLoginPool(
                module=settings.login_pool_module,
                python_relative=settings.login_pool_python_relative,
                roots=settings.registry_root_candidates,
                draw_timeout_seconds=settings.login_draw_timeout_seconds,
            ),
            # Account steering (OMN-23636): off unless the pool node's overlay switches it on.
            login_steer=lane_start_steer(),
        )
        return RemoteLaneStartOrchestrator(
            settings=settings,
            host_pool=host_pool,
            ledger=ledger,
            ledger_reader=ledger_file,
            host=HandlerRemoteLaneStartEffect(transport),
            login=transport,
            receipts=FileReceiptSink(settings.receipt_dir),
            echo=echo,
            sleep=sleep,
            stop_requested=stop_requested,
            requesting_host=socket.gethostname().split(".", 1)[0],
            host_availability=host_availability,
            draining_hosts=draining_hosts,
        )

    return HandlerRemoteLaneStart(build)


__all__ = ["HandlerRemoteLaneStart", "build_real"]
