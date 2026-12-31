# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Start one lab lane: the node's handler over the orchestration core (OMN-22848).

``handle(request) -> result`` runs the whole sequence with the collaborators the handler was
built with. ``build_real`` wires the real backends from the overlay: the ssh transport, the
ledger append effect over the ledger writer command and the ledger file, the receipt file.
"""

from __future__ import annotations

import functools
import json
import socket
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from omnibase_spi.protocols.lane import ProtocolLaneHostPool

from omnimarket.handlers.node_timeouts_reader import load_node_timeouts
from omnimarket.handlers.process_environment import process_environment
from omnimarket.models.engine_login import (
    ModelEngineLoginPool,
)
from omnimarket.models.remote_lane_placement.model_remote_lane_placement import (
    EnumRemoteLaneOutcome,
    ModelRemoteLaneHostReading,
    ModelRemoteLaneHostVerdict,
    ModelRemoteLanePlacementRequest,
    ModelRemoteLanePlacementResult,
)
from omnimarket.nodes.node_claude_token_pool_effect.handlers.handler_pool_steering import (
    lane_start_steer,
)
from omnimarket.nodes.node_floor_fill_orchestrator.models.model_floor_fill_live_settings import (
    LIVE_OVERLAY_SECTION,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    FloorFillUnreadableError,
    ProtocolFloorStateStore,
)
from omnimarket.nodes.node_floor_fill_orchestrator.runtime_floor_fill_orchestrator import (
    overlay_from_roots,
)
from omnimarket.nodes.node_floor_fill_orchestrator.runtime_floor_fill_work_queue import (
    live_store,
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
    lab_host_table_unavailable,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.models.model_lane_place import (
    EnumLanePlaceOperation,
    ModelLanePlaceRequest,
    ModelLanePlaceResult,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.models.model_remote_lane_start import (
    EnumRemoteLaneStartOutcome,
    ModelRemoteLaneStartRequest,
    ModelRemoteLaneStartResult,
    ModelRemoteLaneStartSettings,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.orchestration.core import (
    FileReceiptSink,
    RemoteLaneStartOrchestrator,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.protocols.protocol_lane_placement import (
    LanePlacementStep,
)
from omnimarket.nodes.node_work_ledger_append_effect.local_serve import (
    local_serve_handler,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols.local_ledger_append_command import (
    LocalLedgerAppendCommand,
    LocalLedgerFile,
)

#: The endings after which the engine may still be running, so its place stays taken until the lease lapses.
_ENGINE_MAY_RUN = frozenset(
    {
        EnumRemoteLaneStartOutcome.START_UNRESOLVED,
        EnumRemoteLaneStartOutcome.STOP_REFUSED,
    }
)


class LanePlaces:
    """The one owner of the hosts' free places: one row per host of live leases, under a conditional write.

    ``store`` answers None where the deployment declares no shared store; every launcher then places from its own
    reading alone. A store that is declared and cannot be read leaves no room.
    """

    def __init__(
        self,
        *,
        store: Callable[[], ProtocolFloorStateStore | None],
        now: Callable[[], datetime],
        unseen_seconds: float,
    ) -> None:
        self._store = store
        self._now = now
        #: How long after its take a lane may still be missing from a reading a launcher places from.
        self._unseen = timedelta(seconds=unseen_seconds)

    def handle(self, request: ModelLanePlaceRequest) -> ModelLanePlaceResult:
        try:
            return self._judge(request)
        except (FloorFillUnreadableError, ValueError, KeyError, OSError) as exc:
            return ModelLanePlaceResult(
                host=request.host, room=0, unreadable=f"{type(exc).__name__}: {exc}"
            )

    def _judge(self, request: ModelLanePlaceRequest) -> ModelLanePlaceResult:
        free = request.slots
        if request.cap > 0:
            free = min(free, request.cap - request.placed)
        store = self._store()
        if store is None:
            room = max(0, free)
            return ModelLanePlaceResult(
                host=request.host,
                room=room,
                taken=request.operation is EnumLanePlaceOperation.TAKE and room > 0,
            )
        key = f"lane-place:{request.host}"
        # A lost conditional write means another launcher wrote the row: read it again and judge again.
        for _ in range(64):
            read = store.load(key)
            now = self._now()
            rows = json.loads(read.payload) if read.payload else {}
            live = {
                holder: (taken, until)
                for holder, (taken, until) in rows.items()
                if datetime.fromisoformat(until) > now
            }
            unseen = sum(
                datetime.fromisoformat(taken) > now - self._unseen
                for taken, _until in live.values()
            )
            room = max(0, free - unseen)
            if request.cap > 0:
                room = max(0, min(room, request.cap - len(live)))
            taken = False
            if request.operation is EnumLanePlaceOperation.READ:
                return ModelLanePlaceResult(host=request.host, room=room)
            if request.operation is EnumLanePlaceOperation.TAKE:
                if not room:
                    return ModelLanePlaceResult(host=request.host, room=0)
                until = now + timedelta(seconds=request.lease_seconds)
                live[request.holder] = (now.isoformat(), until.isoformat())
                taken = True
            elif live.pop(request.holder, None) is None:
                return ModelLanePlaceResult(host=request.host, room=room)
            if store.compare_and_set(
                key, read.version, read.version + 1, json.dumps(live, sort_keys=True)
            ):
                return ModelLanePlaceResult(host=request.host, room=room, taken=taken)
        raise ValueError("place-row-contended")


class LeasedPlacement:
    """The placement step over the shared places, for one lane start: it chooses among the room that is left and
    takes a lease on the chosen host, so a launcher with the same reading cannot take the same place."""

    def __init__(
        self,
        inner: LanePlacementStep,
        places: LanePlaces,
        *,
        lease_seconds: int,
        echo: Callable[[str], None] = print,
    ) -> None:
        self._inner = inner
        self._places = places
        self._lease_seconds = lease_seconds
        self._echo = echo
        self._host = ""
        self._holder = uuid.uuid4().hex

    def _ask(
        self, operation: EnumLanePlaceOperation, reading: ModelRemoteLaneHostReading
    ) -> ModelLanePlaceResult:
        return self._places.handle(
            ModelLanePlaceRequest(
                operation=operation,
                host=reading.name,
                holder=self._holder,
                slots=reading.lane_slots,
                cap=reading.lane_cap,
                placed=reading.placed,
                lease_seconds=self._lease_seconds,
            )
        )

    def handle(
        self, request: ModelRemoteLanePlacementRequest
    ) -> ModelRemoteLanePlacementResult:
        lost: set[str] = set()
        while True:
            judged: list[ModelRemoteLaneHostReading] = []
            for reading in request.readings:
                answer = self._ask(EnumLanePlaceOperation.READ, reading)
                if answer.unreadable:
                    return self._unreadable(request, answer)
                room = 0 if reading.name in lost else answer.room
                judged.append(reading.model_copy(update={"lane_slots": room}))
            decision = self._inner.handle(
                request.model_copy(update={"readings": tuple(judged)})
            )
            if (
                decision.outcome is not EnumRemoteLaneOutcome.ADMITTED
                or decision.host is None
            ):
                return decision
            chosen = next(r for r in request.readings if r.name == decision.host)
            took = self._ask(EnumLanePlaceOperation.TAKE, chosen)
            if took.unreadable:
                return self._unreadable(request, took)
            if took.taken:
                self._host = chosen.name
                return decision
            # Another launcher took the last place since the room was read: choose again without this host.
            lost.add(chosen.name)

    @staticmethod
    def _unreadable(
        request: ModelRemoteLanePlacementRequest, answer: ModelLanePlaceResult
    ) -> ModelRemoteLanePlacementResult:
        return ModelRemoteLanePlacementResult(
            host=None,
            engine=request.engine,
            verdicts=(
                ModelRemoteLaneHostVerdict(
                    host=answer.host,
                    reason=f"places-unreadable: {answer.unreadable}",
                ),
            ),
        )

    def release(self, outcome: EnumRemoteLaneStartOutcome) -> None:
        """Give the place back once no engine of this start can be running; a failed release lapses on its own."""
        if not self._host or outcome in _ENGINE_MAY_RUN:
            return
        answer = self._places.handle(
            ModelLanePlaceRequest(
                operation=EnumLanePlaceOperation.RELEASE,
                host=self._host,
                holder=self._holder,
            )
        )
        if answer.unreadable:
            self._echo(
                f"REMOTE-LANE-PLACE-KEPT host={self._host}: {answer.unreadable}; the lease lapses on its own"
            )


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
        orchestrator = self._build(request)
        result = orchestrator.run(request)
        if isinstance(orchestrator.placement, LeasedPlacement):
            orchestrator.placement.release(result.outcome)
        return result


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
    places_store: ProtocolFloorStateStore | None = None,
) -> HandlerRemoteLaneStart:
    """The real-backend wiring; every value comes from the overlay or the request.

    ``host_availability`` reads which hosts the lab host table keeps out of placement (the real table by default; a
    test names its own). ``draining_hosts`` names hosts the caller knows are draining; without it the drain mark is read from
    each host's capacity advertisement through the pool snapshot, at placement and again before the engine starts. ``host_runner`` is the command runner under the ssh transport (the real
    subprocess runner by default; a test injects a spy to read that ``start_mode: observe`` never reaches it).
    ``places_store`` holds the hosts' place leases that every launcher shares. By default it is the fill's live store,
    where the deployment's overlay declares one; an observe-mode start takes no place.
    """
    timeouts = load_node_timeouts("node_remote_lane_start_orchestrator")

    def open_places_store() -> ProtocolFloorStateStore | None:
        if places_store is not None:
            return places_store
        if LIVE_OVERLAY_SECTION not in (overlay_from_roots() or {}):
            echo("REMOTE-LANE-PLACES-UNLEASED: no shared place store is declared here")
            return None
        return live_store(process_environment())

    places = LanePlaces(
        store=functools.cache(open_places_store),
        now=lambda: datetime.now(UTC),
        unseen_seconds=timeouts.get("place_unseen"),
    )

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
        orchestrator = RemoteLaneStartOrchestrator(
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
        if settings.start_mode == "act":
            lease_hours = (
                settings.est_hours
                if request.timeout_min is None
                else request.timeout_min / 60 + 1
            )
            orchestrator.placement = LeasedPlacement(
                orchestrator.placement,
                places,
                lease_seconds=int(lease_hours * 3600),
                echo=echo,
            )
        return orchestrator

    return HandlerRemoteLaneStart(build)


__all__ = ["HandlerRemoteLaneStart", "build_real"]
