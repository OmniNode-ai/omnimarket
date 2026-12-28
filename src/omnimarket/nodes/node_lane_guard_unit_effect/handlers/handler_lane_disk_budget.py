# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Hold every guarded lane of a host to the size the settings store allows its own folders (OMN-28680).

The guard bounds a lane's time, memory, processor and process count, and nothing on disk. This handler is one pass over
the units ``onexlane-<lane>-<id>`` that run on the host, started by a host timer:

- a unit's own folders are its run folder, the ``.ctx`` folder beside it and the lane's folder of worktrees;
- past the stored share of the limit the lane gets one message row;
- past the limit the unit is stopped the way an outside stop is (notice first, then the end), its end record gets the
  cause ``disk_budget`` with the size and the limit, and one row says so.

It removes no file. A lane can pass the limit by what it writes between two passes.
"""

import argparse
import json
import os
import re
import shlex
import signal
import sys
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from pathlib import Path
from uuid import uuid4

import yaml
from omnibase_core.container import ModelONEXContainer
from omnibase_core.utils.util_run_coro_sync import run_coro_sync

from omnimarket.handlers.overlay_store.snapshot_document import (
    StoreSnapshotUnusableError,
    read_snapshot_overlay,
)
from omnimarket.handlers.tick_unit_arguments import (
    add_tick_arguments,
    write_tick_heartbeat,
)
from omnimarket.models.lane_closeout.model_lane_guard_end_record import (
    EnumLaneGuardEndCause,
    ModelLaneGuardEndRecord,
)
from omnimarket.models.overlay_documents.model_lane_disk_limits_overlay import (
    ModelLaneDiskLimit,
    ModelLaneDiskLimitsOverlay,
)
from omnimarket.nodes.node_lane_guard_unit_effect import (
    runtime_lane_guard_host as host,
)
from omnimarket.nodes.node_lane_guard_unit_effect.models.model_lane_disk_budget import (
    EnumLaneDiskBudgetState,
    ModelLaneDiskBudgetDeclaration,
    ModelLaneDiskBudgetRequest,
    ModelLaneDiskBudgetResult,
    ModelLaneDiskReading,
)
from omnimarket.nodes.node_lane_guard_unit_effect.protocols.protocol_lane_disk_budget_ports import (
    LANE_DISK_BUDGET_PORTS,
    ProtocolLaneDiskBudgetPorts,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    CommandLedgerAppender,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ModelAppendOutcome,
)

CONTRACT = files("omnimarket.nodes.node_lane_guard_unit_effect") / "contract.yaml"
LIMITS_OVERLAY_ID = "lane_disk_limits"
STATE_FILE = "told.json"
EXIT_SETTINGS_UNUSABLE = 3
State = EnumLaneDiskBudgetState


def expanded(path: str) -> str:
    """A stored path as the host reads it: ``$VAR`` is the host unit's own environment."""
    return os.path.realpath(os.path.expandvars(path))


def held_bytes(folders: Sequence[str]) -> dict[str, int]:
    """The bytes each direct entry of ``folders`` holds on disk, keyed by its path.

    A file that is also linked from outside the folders (one of the shared package store) costs the lane nothing and is not
    counted; one linked only inside them is counted once, for the first entry that holds it. A folder inside another of
    the list is read once. No link is followed. What vanishes or cannot be read during the walk is skipped."""
    given = sorted({os.path.realpath(f) for f in folders})
    roots = [
        r
        for r in given
        if not any(r != o and r.startswith(o.rstrip("/") + "/") for o in given)
    ]
    held: dict[str, int] = {}
    linked: dict[tuple[int, int], tuple[int, int, int, str]] = {}
    stack: list[tuple[str, str]] = [(root, "") for root in roots]
    while stack:
        folder, top = stack.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    owner = top or entry.path
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append((entry.path, owner))
                            continue
                        stat = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    size = stat.st_blocks * 512
                    if stat.st_nlink == 1:
                        held[owner] = held.get(owner, 0) + size
                        continue
                    key = (stat.st_dev, stat.st_ino)
                    met = linked.get(key, (0, 0, 0, owner))
                    linked[key] = (met[0] + 1, stat.st_nlink, size, met[3])
        except OSError:
            continue
    for met_links, all_links, size, owner in linked.values():
        if met_links >= all_links:
            held[owner] = held.get(owner, 0) + size
    return held


class HandlerLaneDiskBudget:
    """One pass: read every guarded unit's own folders, tell a lane near the limit, stop one past it."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._ports: ProtocolLaneDiskBudgetPorts = container.get_service(
            LANE_DISK_BUDGET_PORTS
        )

    def handle(self, request: ModelLaneDiskBudgetRequest) -> ModelLaneDiskBudgetResult:
        limits = self._ports.limits()
        if limits is None:
            return self._unlimited(
                request, "the host's copy of the settings store holds no size limits"
            )
        limit = limits.hosts.get(request.host_name)
        if limit is None:
            return self._unlimited(
                request, "the settings store holds no size limit for the host"
            )
        table = self._ports.processes()
        readings = [
            self._read(unit, table, limit)
            for unit in sorted({p.tag for p in table if p.tag})
            if unit.startswith(host.UNIT_PREFIX)
        ]
        errors: list[str] = []
        if not request.dry_run:
            readings = self._stop_over(readings, errors)
            self._write_rows(request, limit, readings, errors)
        return ModelLaneDiskBudgetResult(
            host_name=request.host_name,
            limited=True,
            readings=tuple(readings),
            errors=tuple(errors),
        )

    def _unlimited(
        self, request: ModelLaneDiskBudgetRequest, why: str
    ) -> ModelLaneDiskBudgetResult:
        return ModelLaneDiskBudgetResult(
            host_name=request.host_name, limited=False, why=why
        )

    @staticmethod
    def _guard_of(unit: str, table: Sequence[host.Proc]) -> host.Proc | None:
        """The guard program that started the unit: the parent of its oldest process, by its own command line."""
        members = [p for p in table if p.tag == unit]
        if not members:
            return None
        parent = max(members, key=lambda p: (p.age_s, -p.pid)).ppid
        named = re.compile(rf"(?:^|\s)--unit {re.escape(unit)}(?:\s|$)")
        return next((p for p in table if p.pid == parent and named.search(p.cmd)), None)

    @staticmethod
    def _flag(guard: host.Proc | None, name: str) -> str:
        """The value the unit's guard was started with for one flag; empty when it has none."""
        said = re.search(rf"\s--{name} (\S+)", guard.cmd) if guard else None
        return said.group(1) if said else ""

    def _read(
        self,
        unit: str,
        table: Sequence[host.Proc],
        limit: ModelLaneDiskLimit,
    ) -> ModelLaneDiskReading:
        guard = self._guard_of(unit, table)
        lane = (
            self._flag(guard, "lane")
            or unit.removeprefix(host.UNIT_PREFIX).rpartition("-")[0]
        )
        limit_bytes = limit.limit_gib * host.GIB
        first = max(
            (p for p in table if p.tag == unit), key=lambda p: (p.age_s, -p.pid)
        )
        stands = Path(os.path.realpath(self._ports.folder_of(first.pid) or os.sep))
        runs = next(
            (
                folder
                for folder in map(Path, map(expanded, limit.runs_dirs))
                if stands.is_relative_to(folder)
            ),
            stands,
        )
        inside = stands.relative_to(runs).parts
        if not inside or inside[0].startswith("."):
            return ModelLaneDiskReading(
                unit=unit,
                lane=lane,
                state=State.UNREAD,
                limit_bytes=limit_bytes,
                why="its first process stands in no run folder of the declared runs folders",
            )
        run = runs / inside[0].removesuffix(".ctx")
        own = [str(run), f"{run}.ctx"]
        worktrees_dir = self._flag(guard, "worktrees-dir")
        if worktrees_dir and "/" not in lane and not lane.startswith("."):
            own.append(os.path.join(expanded(worktrees_dir), lane))
        folders = tuple(f for f in own if os.path.isdir(f))
        held = held_bytes(folders)
        total = sum(held.values())
        state = State.UNDER
        if total > limit_bytes:
            state = State.STILL_RUNNING
        elif total * 100 >= limit_bytes * limit.warn_percent:
            state = State.WARNED
        return ModelLaneDiskReading(
            unit=unit,
            lane=lane,
            state=state,
            held_bytes=total,
            limit_bytes=limit_bytes,
            largest=max(held, key=lambda path: (held[path], path)) if held else "",
            folders=folders,
        )

    def _stop_over(
        self,
        readings: Sequence[ModelLaneDiskReading],
        errors: list[str],
    ) -> list[ModelLaneDiskReading]:
        """Stop every unit past the limit: all are asked first, then each is waited for."""
        table = (
            self._ports.processes()
        )  # the walk took time: a pid of the first table may be another process now
        ended: dict[str, ModelLaneDiskReading] = {}
        over: dict[str, ModelLaneDiskReading] = {}
        for r in readings:
            if r.state is State.STILL_RUNNING and any(p.tag == r.unit for p in table):
                over[r.unit] = r
            elif r.state is State.STILL_RUNNING:
                ended[r.unit] = r.model_copy(
                    update={
                        "state": State.UNREAD,
                        "why": "it ended by itself before it was stopped",
                    }
                )
        guards = {unit: self._guard_of(unit, table) for unit in over}
        for unit, guard in guards.items():
            if guard is None:
                host.reap_unit(unit)
                continue
            try:
                os.kill(guard.pid, signal.SIGTERM)
            except OSError as exc:
                errors.append(f"{unit}: its guard took no stop ({type(exc).__name__})")
        until = time.monotonic() + host.STOP_NOTICE_S + host.KILL_AFTER_S
        for unit, reading in over.items():
            while self._runs(unit, guards[unit]) and time.monotonic() < until:
                time.sleep(self._ports.declared().stop_poll_seconds)
            if self._runs(unit, guards[unit]):
                host.reap_unit(unit)
                time.sleep(self._ports.declared().stop_poll_seconds)
            if self._runs(unit, guards[unit]):
                errors.append(f"{unit}: still running after the stop")
                continue
            record_dir = self._flag(guards[unit], "record-dir")
            named = bool(record_dir) and self._name_cause(
                reading, expanded(record_dir), errors
            )
            ended[unit] = reading.model_copy(
                update={"state": State.STOPPED, "record_named": named}
            )
        return [ended.get(r.unit, r) for r in readings]

    def _runs(self, unit: str, guard: host.Proc | None) -> bool:
        """A process of the unit is left, or its guard, which writes the end record last."""
        table = self._ports.processes()
        return any(
            p.tag == unit
            or (guard is not None and p.pid == guard.pid and p.cmd == guard.cmd)
            for p in table
        )

    @staticmethod
    def _name_cause(
        reading: ModelLaneDiskReading, record_dir: str, errors: list[str]
    ) -> bool:
        """Name the cause in the end record the guard left; the trees and their unpushed commits stay as it read them."""
        try:
            record = ModelLaneGuardEndRecord.model_validate_json(
                (Path(record_dir) / f"{reading.unit}.json").read_text(encoding="utf-8")
            )
            named = record.model_copy(
                update={
                    "cause": EnumLaneGuardEndCause.DISK_BUDGET,
                    "disk_held_bytes": reading.held_bytes,
                    "disk_limit_bytes": reading.limit_bytes,
                }
            )
            host.write_end_record(
                record_dir, reading.unit, named.model_dump(mode="json")
            )
        except (OSError, ValueError) as exc:
            errors.append(
                f"{reading.unit}: no end record names the cause ({type(exc).__name__})"
            )
            return False
        return True

    def _write_rows(
        self,
        request: ModelLaneDiskBudgetRequest,
        limit: ModelLaneDiskLimit,
        readings: Sequence[ModelLaneDiskReading],
        errors: list[str],
    ) -> None:
        """One message to a lane near the limit, once per unit, and one row per unit that was over it."""
        declared = self._ports.declared()
        path = Path(request.state_dir) / STATE_FILE
        try:
            told = set(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            told = set()
        # A message is named by its second and sender, so each row of a pass gets a second of its own.
        now = datetime.now(UTC)
        for n, reading in enumerate(readings):
            over = reading.state in (State.STOPPED, State.STILL_RUNNING)
            if not over and (reading.state is not State.WARNED or reading.unit in told):
                continue
            stamp = (now + timedelta(seconds=n)).strftime(host.RECORD_STAMP)
            size = (
                f"{reading.held_bytes / host.GIB:.1f} of {limit.limit_gib} GiB, most in "
                f"{reading.largest}"
            )
            if over:
                done = "stopped" if reading.state is State.STOPPED else "stop-failed"
                row = (
                    f"{stamp} | STATUS | lane={declared.lane} | ticket={declared.ticket}"
                    f" | actor=script:{declared.lane} | model=none | action=disk-budget | decision={done}"
                    f" | cause={EnumLaneGuardEndCause.DISK_BUDGET.value} | host={request.host_name}"
                    f" | about={reading.lane} | unit={reading.unit} | the own folders of {reading.lane} held {size};"
                    " nothing was deleted"
                )
            else:
                row = (
                    f"{stamp} | MSG | from={declared.lane} | to={reading.lane} | id={stamp}-{declared.lane}"
                    f" | ticket={declared.ticket} | your own folders on {request.host_name} hold {size}; at the limit your"
                    " run is stopped with the cause disk_budget and nothing is deleted. Push your commits now and remove"
                    " what you can rebuild"
                )
            outcome = self._ports.append(row)
            if not outcome.ok:
                errors.append(
                    f"{reading.unit}: row not written: {outcome.status} {outcome.message}"
                )
            elif not over:
                told.add(reading.unit)
        path.parent.mkdir(parents=True, exist_ok=True)
        held = path.with_suffix(".tmp")
        held.write_text(json.dumps(sorted(told & {r.unit for r in readings})))
        held.replace(path)


class HostLaneDiskBudgetPorts:
    """This host's process table, its kept copy of the settings store and its command for a row of the work record."""

    def __init__(self, environ: Mapping[str, str]) -> None:
        self._environ = environ
        document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
        self._declared = ModelLaneDiskBudgetDeclaration(**document["disk_budget"])

    def declared(self) -> ModelLaneDiskBudgetDeclaration:
        return self._declared

    def host_name(self) -> str:
        return self._environ.get(self._declared.host_name_env, "")

    def limits(self) -> ModelLaneDiskLimitsOverlay | None:
        return read_snapshot_overlay(
            LIMITS_OVERLAY_ID,
            ModelLaneDiskLimitsOverlay,
            expanded(self._declared.store_snapshot_root),
        )

    def processes(self) -> Sequence[host.Proc]:
        return host.read_proc_table()

    def folder_of(self, pid: int) -> str:
        try:
            return os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            return ""

    def append(self, row: str) -> ModelAppendOutcome:
        command = shlex.split(
            self._environ.get(self._declared.ledger_append_command_env, "")
        )
        if not command:
            return ModelAppendOutcome(
                status="error",
                message=f"{self._declared.ledger_append_command_env} is not set",
            )
        return CommandLedgerAppender(
            command,
            self._declared.lane,
            self.host_name(),
            self._declared.ledger_append_timeout_seconds,
        ).append(row + "\n", str(uuid4()))


def build_container(ports: ProtocolLaneDiskBudgetPorts) -> ModelONEXContainer:
    """The container one pass runs from: the ports and the handler."""
    container = ModelONEXContainer()
    registry = container.service_registry
    run_coro_sync(
        registry.register_instance(interface=LANE_DISK_BUDGET_PORTS, instance=ports)
    )
    run_coro_sync(
        registry.register_instance(
            interface=HandlerLaneDiskBudget, instance=HandlerLaneDiskBudget(container)
        )
    )
    return container


def run(argv: Sequence[str], environ: Mapping[str, str]) -> int:
    """The host timer's call: one pass, one JSON line, the exit code the unit records."""
    ports = HostLaneDiskBudgetPorts(environ)
    parser = argparse.ArgumentParser(prog=ports.declared().lane)
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    add_tick_arguments(parser)
    args = parser.parse_args(list(argv))
    if args.probe:
        sys.stdout.write(json.dumps({"status": "probe_ok"}) + "\n")
        return 0
    if not ports.host_name() or not args.state_dir:
        parser.error(
            f"--state-dir and the variable {ports.declared().host_name_env} are required"
        )
    handler = build_container(ports).get_service(HandlerLaneDiskBudget)
    try:
        result = handler.handle(
            ModelLaneDiskBudgetRequest(
                host_name=ports.host_name(),
                state_dir=str(args.state_dir),
                dry_run=args.dry_run,
            )
        )
        code = int(bool(result.errors))
        line: dict[str, object] = result.model_dump(mode="json")
    except StoreSnapshotUnusableError as exc:
        code = EXIT_SETTINGS_UNUSABLE
        line = {"status": "settings_unusable", "detail": str(exc)}
    write_tick_heartbeat(args.state_dir, code=code, line=line)
    sys.stdout.write(json.dumps(line, sort_keys=True) + "\n")
    return code


__all__ = [
    "HandlerLaneDiskBudget",
    "HostLaneDiskBudgetPorts",
    "build_container",
    "held_bytes",
    "run",
]
