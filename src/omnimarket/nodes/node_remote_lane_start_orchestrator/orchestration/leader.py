# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane leader: place, claim, start, supervise and close one remote lane on the Claude engine, lab placement.

The leader writes the lane's CLAIM and receipt and appends its TERMINAL (a STATUS when the
lane wrote its own closing row). Hosts are reached only through the injected
ProtocolLaneHostTransport (by the start effect, in process); placement readings come from
ProtocolLaneHostPool; the lane's own rows are read from ProtocolWorkLedgerStore; the time is
ProtocolClock's. Every limit, name and path is a ``remote_lane_start.*`` overlay key.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from datetime import datetime
from typing import Any

from omnibase_spi.contracts.services import ModelLaneHostPoolRequest, ModelLaneHostRef
from omnibase_spi.protocols.core.protocol_clock import ProtocolClock
from omnibase_spi.protocols.lane import (
    ProtocolLaneHostPool,
    ProtocolLaneHostTransport,
    ProtocolWorkLedgerStore,
)

from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_remote_lane_close_compute.handlers.handler_remote_lane_result import (
    HandlerRemoteLaneResult,
)
from omnimarket.nodes.node_remote_lane_close_compute.models import (
    ModelRemoteLaneResultRequest,
)
from omnimarket.nodes.node_remote_lane_compute.handlers.handler_remote_lane_placement import (
    HandlerRemoteLanePlacement,
)
from omnimarket.nodes.node_remote_lane_compute.models import EnumRemoteLaneOutcome
from omnimarket.nodes.node_remote_lane_effect.handlers.handler_remote_lane_ref import (
    HandlerRemoteLaneRef,
)
from omnimarket.nodes.node_remote_lane_effect.models import ModelRemoteLaneRefRequest
from omnimarket.nodes.node_remote_lane_start_effect.models.model_remote_lane_start_effect import (
    EnumRemoteLaneStartAction,
    EnumRemoteLaneStartOutcome,
    ModelRemoteLaneStartRequest,
    ModelRemoteLaneStartResult,
)
from omnimarket.nodes.node_remote_lane_start_effect.models.model_remote_lane_start_overlay import (
    ModelRemoteLaneStartEffectOverlay,
)
from omnimarket.nodes.node_remote_lane_start_effect.operations.lane_host_operations import (
    LaneHostOperations,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.models.model_remote_lane_start_orchestrator import (
    EnumRemoteLaneStartStatus,
    ModelRemoteLaneStartOverlay,
    ModelRemoteLaneStartRunRequest,
    ModelRemoteLaneStartRunResult,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.orchestration import core
from omnimarket.nodes.node_work_ledger_append_effect.handlers.handler_work_ledger_append_effect import (
    HandlerWorkLedgerAppendEffect,
)

STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
Status = EnumRemoteLaneStartStatus
Action = EnumRemoteLaneStartAction
# The transport method each host-reaching action calls; write_receipt reaches no host.
HOST_COMMANDS = {
    Action.PREPARE_WORKTREE: "prepare_worktree",
    Action.START_ENGINE: "start_engine_detached",
    Action.READ_ENGINE_EXIT: "read_engine_exit",
    Action.STOP_ENGINE: "stop_engine",
    Action.READ_LOG_TAIL: "read_log_tail",
}


class LaneStartLeader:
    """One instance leads one lane run."""

    def __init__(
        self,
        *,
        pool: ProtocolLaneHostPool,
        transport: ProtocolLaneHostTransport,
        store: ProtocolWorkLedgerStore,
        clock: ProtocolClock,
        overlay: ModelRemoteLaneStartOverlay,
        start_overlay: ModelRemoteLaneStartEffectOverlay,
        append: HandlerWorkLedgerAppendEffect,
        placement: HandlerRemoteLanePlacement,
        close: HandlerRemoteLaneResult,
        ref: HandlerRemoteLaneRef,
        sleep: Callable[[float], object] | None = None,
    ) -> None:
        self.pool = pool
        self.store = store
        self.clock = clock
        self.overlay = overlay
        self.start_effect = LaneHostOperations(transport, start_overlay)
        self.append_effect = append
        self.placement_compute = placement
        self.close_compute = close
        self.ref_resolver = ref
        self.stop_event = threading.Event()
        self.sleep = sleep if sleep is not None else self.stop_event.wait

    def request_stop(self) -> None:
        """A SIGTERM to the leader: stop the engine at the next poll."""
        self.stop_event.set()

    def stamp(self) -> str:
        return self.clock.now().strftime(STAMP_FORMAT)

    def handle(
        self, request: ModelRemoteLaneStartRunRequest
    ) -> ModelRemoteLaneStartRunResult:
        run = _Run(self, request)
        return run.execute()

    def act(
        self, run: _Run, action: Action, **fields: object
    ) -> ModelRemoteLaneStartResult:
        if action in HOST_COMMANDS:
            run.commands.append(f"host:{HOST_COMMANDS[action]}")
        return self.start_effect.handle(
            ModelRemoteLaneStartRequest(
                action=action,
                host=run.host_ref,
                lane=run.request.lane,
                run_id=run.request.run_id,
                **fields,
            )
        )

    def append_rows(
        self, run: _Run, kind: str, rows: str, extra: str = ""
    ) -> ModelWorkLedgerAppendReceipt:
        request_id = core.request_uuid(
            kind, run.request.lane, run.request.attempt, extra
        )
        run.ledger_calls.append(f"ledger:{kind}")
        return self.append_effect.handle(
            ModelWorkLedgerAppendRequest(
                request_id=request_id,
                rows=rows,
                requested_by_lane=run.request.lane,
                requesting_host=self.overlay.requesting_host,
                requested_at=self.clock.now(),
            ),
            writer_principal=self.overlay.writer_principal,
        )


class _Run:
    """The state of one lane start."""

    def __init__(
        self,
        owner: LaneStartLeader,
        request: ModelRemoteLaneStartRunRequest,
    ) -> None:
        self.o = owner
        self.request = request
        self.commands: list[str] = []
        self.ledger_calls: list[str] = []
        self.lines: list[str] = []
        self.host_ref: ModelLaneHostRef | None = None
        self.started_at: datetime = owner.clock.now()
        self.receipt: dict[str, Any] = {
            "lane": request.lane,
            "run_id": request.run_id,
            "model": request.model,
            "ticket": request.ticket,
            "key": request.key,
            "started_at": self.started_at.strftime(STAMP_FORMAT),
            "status": "placing",
            "final": False,
        }
        self.claim_stamp: str | None = None
        self.terminal_stamp: str | None = None
        self.terminal_kind: str | None = None

    # ------------------------------------------------------------------ the end

    def end(
        self, status: Status, *, reason: str | None = None, final: bool = True
    ) -> ModelRemoteLaneStartRunResult:
        code = self.o.overlay.exit_codes[status.value]
        host = self.host_ref.name if self.host_ref else None
        ended = self.o.clock.now()
        duration = round((ended - self.started_at).total_seconds(), 1)
        self.receipt.update(
            status=status.value,
            final=final,
            exit_code=code,
            ended_at=ended.strftime(STAMP_FORMAT),
            duration_s=duration,
            host=host,
        )
        if reason:
            self.receipt["reason"] = reason
        self.write_receipt()
        self.lines.append(
            f"{'OK' if code == 0 else 'FAILED'} remote-lane lane={self.request.lane} "
            f"host={host or 'none'} status={status.value} exit={code} duration_s={duration}"
        )
        return ModelRemoteLaneStartRunResult(
            status=status,
            exit_code=code,
            host=host,
            claim_stamp=self.claim_stamp,
            terminal_stamp=self.terminal_stamp,
            terminal_kind=self.terminal_kind,
            host_commands=tuple(self.commands),
            lines=tuple(self.lines),
            receipt=dict(self.receipt),
            reason=reason,
        )

    def write_receipt(self) -> None:
        written = self.o.act(
            self,
            Action.WRITE_RECEIPT,
            receipt_json=json.dumps(self.receipt, sort_keys=True),
        )
        if written.receipt_path and not any(
            line.startswith("RECEIPT ") for line in self.lines
        ):
            self.lines.append(f"RECEIPT {written.receipt_path}")

    # ------------------------------------------------------------------ the sequence

    def execute(self) -> ModelRemoteLaneStartRunResult:
        o, req = self.o, self.request
        # 1. Refuse early: the shape, before any placement or CLAIM.
        if (
            req.engine not in o.overlay.supported_engines
            or req.placement not in o.overlay.supported_placements
        ):
            reason = (
                f"unsupported shape engine={req.engine} placement={req.placement}: "
                f"supported engines {sorted(o.overlay.supported_engines)}, "
                f"placements {sorted(o.overlay.supported_placements)}"
            )
            self.lines.append(f"REMOTE-LANE-UNSUPPORTED-SHAPE {reason}")
            return self.end(Status.UNSUPPORTED_SHAPE, reason=reason)
        # 2. Place.
        snapshot = o.pool.read_pool(
            ModelLaneHostPoolRequest(
                engine=req.engine, pinned_host=req.pinned_host, lane=req.lane
            )
        )
        placed = o.placement_compute.handle(
            core.placement_request(
                snapshot, engine=req.engine, pinned_host=req.pinned_host, lane=req.lane
            )
        )
        reading = next((r for r in snapshot.readings if r.name == placed.host), None)
        if placed.outcome is not EnumRemoteLaneOutcome.ADMITTED or reading is None:
            text = f"{placed.outcome.value}: " + " ".join(
                f"{v.host}={v.reason}" for v in placed.verdicts
            )
            self.lines.append(f"REMOTE-LANE-NO-HOST {text}")
            return self.end(Status.UNPLACED, reason=text)
        self.host_ref = ModelLaneHostRef(
            name=reading.name, target=reading.target, local=reading.local
        )
        self.receipt.update(
            host=reading.name, target=reading.target, status="preparing"
        )
        self.lines.append(
            f"placed lane={req.lane} host={reading.name} "
            f"({reading.target or 'launching host'}) free_cores={reading.rank_free or 0.0:.1f}"
        )
        resolved = o.ref_resolver.handle(
            ModelRemoteLaneRefRequest(
                repo=req.repo,
                owner=req.owner,
                ref=req.ref,
                sha=req.sha,
            )
        )
        if resolved.sha is None:
            return self.end(
                Status.REPO_UNRESOLVED, reason=resolved.error or "no sha resolved"
            )
        # 3. Claim: no CLAIM, no lane. Nothing has been issued to a host yet.
        claim = self.claim(reading.name)
        if claim is not None:
            return claim
        self.write_receipt()
        # 4. Start.
        prepared = o.act(
            self,
            Action.PREPARE_WORKTREE,
            repo=req.repo,
            owner=req.owner,
            sha=resolved.sha,
        )
        if (
            prepared.outcome is not EnumRemoteLaneStartOutcome.OK
            or not prepared.workdir
        ):
            self.receipt["error"] = prepared.error
            return self.close(Status.SETUP_FAILED, engine_rc=None, log=[])
        started = o.act(
            self,
            Action.START_ENGINE,
            workdir=prepared.workdir,
            model=req.model,
            brief_path=req.brief_path,
        )
        if started.outcome is EnumRemoteLaneStartOutcome.UNRESOLVED:
            self.receipt["error"] = "the engine start did not settle in time"
            return self.end(Status.START_UNRESOLVED, reason=str(self.receipt["error"]))
        if started.outcome is not EnumRemoteLaneStartOutcome.OK:
            self.receipt["error"] = started.error
            return self.close(Status.START_FAILED, engine_rc=None, log=[])
        self.receipt["status"] = "running"
        self.write_receipt()
        # 5. Supervise.
        return self.supervise()

    def claim(self, host: str) -> ModelRemoteLaneStartRunResult | None:
        o, req = self.o, self.request
        stamp = o.stamp()
        row = core.claim_row(
            stamp=stamp,
            request_id=core.request_uuid("lane-claim", req.lane, req.attempt),
            lane=req.lane,
            ticket=req.ticket,
            host=host,
            run_id=req.run_id,
            key=req.key,
            parent=req.parent,
            actor=o.overlay.claim_actor,
            model=req.model,
            est_hours=o.overlay.claim_est_hours,
            displaces=o.overlay.claim_displaces,
            text=f"remote lane on {host} via the lane start node",
        )
        receipt = o.append_rows(self, "lane-claim", row)
        self.receipt["ledger"] = {"claim": stamp, "claim_output": receipt.message}
        if receipt.status is EnumWorkLedgerAppendStatus.DUPLICATE:
            self.lines.append(
                f"REMOTE-LANE-ALREADY-CLAIMED lane={req.lane} attempt={req.attempt}"
            )
            return self.end(Status.ALREADY_CLAIMED, reason=receipt.message)
        if receipt.status is not EnumWorkLedgerAppendStatus.ACCEPTED:
            self.lines.append(
                f"REMOTE-LANE-LEDGER-REFUSED the CLAIM for {req.lane}: {receipt.message}"
            )
            return self.end(Status.CLAIM_REFUSED, reason=receipt.message)
        self.claim_stamp = stamp
        self.lines.append(f"CLAIM {stamp} lane={req.lane} host={host}")
        return None

    def supervise(self) -> ModelRemoteLaneStartRunResult:
        o = self.o
        offset = 0
        log: list[str] = []

        def drain() -> None:
            nonlocal offset
            tail = o.act(self, Action.READ_LOG_TAIL, offset=offset)
            log.extend(tail.lines)
            offset = tail.next_offset if tail.next_offset is not None else offset

        while True:
            if o.stop_event.is_set():
                return self.stop(log)
            drain()
            seen = o.act(self, Action.READ_ENGINE_EXIT)
            if seen.running is False:
                drain()
                return self.close(Status.DONE, engine_rc=seen.exit_code, log=log)
            o.sleep(o.overlay.poll_interval_seconds)

    def stop(self, log: list[str]) -> ModelRemoteLaneStartRunResult:
        stopped = self.o.act(self, Action.STOP_ENGINE)
        if stopped.confirmed:
            return self.close(
                Status.STOPPED, engine_rc=stopped.exit_code, log=log, outcome="stopped"
            )
        # The engine may still run: no TERMINAL, the CLAIM stays open.
        self.receipt["error"] = stopped.error
        return self.end(Status.STOP_REFUSED, reason=stopped.error)

    # ------------------------------------------------------------------ close

    def close(
        self,
        status: Status,
        *,
        engine_rc: int | None,
        log: list[str],
        outcome: str | None = None,
    ) -> ModelRemoteLaneStartRunResult:
        o, req = self.o, self.request
        assert self.claim_stamp is not None
        assert self.host_ref is not None
        result = core.engine_result(log)
        rc = engine_rc if engine_rc is not None else 1
        final_status = status
        if status is Status.DONE and (rc != 0 or result.is_error):
            final_status = Status.LANE_ERROR
        self.receipt.update(engine_rc=engine_rc, result=result.final_message)
        # The lane's queued rows first, each once, under a request id of its own.
        landed = 0
        for row in o.store.queued_rows(req.lane, req.run_id):
            if not core.row_lane_is(row, req.lane):
                continue
            relayed = o.append_rows(
                self,
                "lane-relay",
                core.with_request_cell(
                    row, core.request_uuid("lane-relay", req.lane, req.attempt, row)
                ),
                extra=row,
            )
            landed += relayed.status is EnumWorkLedgerAppendStatus.ACCEPTED
        self.receipt["relayed_rows"] = landed
        decided = o.close_compute.handle(
            ModelRemoteLaneResultRequest(
                engine_exit_code=rc,
                final_message=result.final_message,
                engine=req.engine,
            )
        )
        closing_outcome = outcome or decided.outcome
        own = core.own_closing_row(
            o.store.rows_for_lane(req.lane), req.lane, self.claim_stamp
        )
        kind = "STATUS" if own else "TERMINAL"
        stamp = o.stamp()
        host = self.host_ref.name
        text = (
            f"remote lane on {host} ended status={final_status.value} engine_rc={engine_rc}"
            + (f"; the lane wrote its own TERMINAL {own}" if own else "")
        )
        extra = {
            **decided.delegation,
            **decided.ledger_cells,
            "status": final_status.value,
        }
        row = core.closing_row(
            kind=kind,
            stamp=stamp,
            request_id=core.request_uuid(f"lane-{kind.lower()}", req.lane, req.attempt),
            lane=req.lane,
            ticket=req.ticket,
            host=host,
            run_id=req.run_id,
            claim_stamp=self.claim_stamp,
            outcome=closing_outcome,
            actor=o.overlay.claim_actor,
            model=req.model,
            extra_cells=extra if kind == "TERMINAL" else {"status": final_status.value},
            text=text,
        )
        appended = o.append_rows(self, f"lane-{kind.lower()}", row)
        self.receipt["ledger"] = {
            **dict(self.receipt.get("ledger") or {}),
            kind.lower(): stamp,
            f"{kind.lower()}_output": appended.message,
        }
        self.receipt["outcome"] = closing_outcome
        if appended.status in (
            EnumWorkLedgerAppendStatus.ACCEPTED,
            EnumWorkLedgerAppendStatus.DUPLICATE,
        ):
            self.terminal_stamp, self.terminal_kind = stamp, kind
        else:
            self.lines.append(
                f"REMOTE-LANE-LEDGER-REFUSED the {kind} for {req.lane}: {appended.message}"
            )
        return self.end(final_status)
