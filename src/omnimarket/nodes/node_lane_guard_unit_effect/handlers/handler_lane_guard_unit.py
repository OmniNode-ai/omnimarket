# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Start, list and stop a lane's engine inside the guard unit ``onexlane-<lane>-<id>`` (OMN-22192).

The bounded scope itself is the stdlib program ``runtime_lane_guard_host`` beside the contract (it ships to a lab
host as text, so it stays stdlib-only and Python 3.9 compatible). This handler is the node's face of it:

- ``start`` runs the command under ``lane_guard_host run`` in its own session and returns the guard's pid;
- ``list`` reads the process table and returns every process tagged with the unit (``ONEX_LANE_GUARD``);
- ``stop`` reaps the unit (the systemd scope when there is one, then every tagged process), re-reads the
  process table and answers ``confirmed_empty`` only when no tagged process is left. A process that
  started its own session (``setsid``) carries the tag, so it is found and killed too.

A lane start is admitted on the target host (OMN-22990): under one lock local to that host the running lane
units are counted and a start at or over the host's cap is refused. ``runtime_lane_guard_start`` runs the same
admission in the foreground for a launcher (``main``).
"""

import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from importlib.resources import files
from itertools import pairwise
from pathlib import Path
from typing import Any

import yaml

from omnimarket.handlers.node_overlay_reader import (
    load_structured_overlay,
    local_host_short_name,
)
from omnimarket.handlers.overlay_keys import resolve_lab_hosts_table
from omnimarket.handlers.overlay_store.snapshot_document import (
    StoreSnapshotUnusableError,
    read_snapshot_overlay,
)
from omnimarket.handlers.process_environment import process_environment
from omnimarket.models.overlay_documents.model_lane_write_limit_overlay import (
    ModelLaneWriteLimitOverlay,
)
from omnimarket.nodes.node_lane_guard_unit_effect import (
    runtime_lane_guard_host as host,
)
from omnimarket.nodes.node_lane_guard_unit_effect.models.model_lane_guard_unit import (
    EnumLaneGuardOperation,
    ModelLaneGuardCoresPerLane,
    ModelLaneGuardMember,
    ModelLaneGuardOverlay,
    ModelLaneGuardUnitRequest,
    ModelLaneGuardUnitResult,
)
from omnimarket.nodes.node_lane_guard_unit_effect.models.model_write_limit import (
    ModelWriteLimitRequest,
)

HOST_PROGRAM = Path(host.__file__)
CONTRACT = files("omnimarket.nodes.node_lane_guard_unit_effect") / "contract.yaml"
CONFIRM_ATTEMPTS = 10
CONFIRM_INTERVAL_S = 0.3


NODE_NAME = "node_lane_guard_unit_effect"
#: The settings record the lane host pool reads its cores per lane from.
POOL_OVERLAY_ID = "node_lane_host_pool_snapshot_effect"

_GUARD_PREFIX_RE = re.compile(
    r"^\S*[Pp]ython[\d.]* (?:-c |\S*lane_guard_host\.py )", re.DOTALL
)
_GUARD_UNIT_RE = re.compile(
    r"\srun --unit (onexlane-[A-Za-z0-9_.-]+) --lane \S* --runtime-s \d+", re.DOTALL
)
_KIND_RE = re.compile(r"\s--kind (lane|tests)\b", re.DOTALL)


def load_guard_overlay(
    environ: Mapping[str, str] | None = None,
) -> ModelLaneGuardOverlay:
    """The end-record settings of the deployed guard, read from the node's overlay."""
    return load_structured_overlay(NODE_NAME, ModelLaneGuardOverlay, environ)


def host_program_source() -> str:
    """The guard program as text, the form a lab host receives it in."""
    return HOST_PROGRAM.read_text(encoding="utf-8")


def _destination_host(target: str) -> str:
    """The short host name of an ssh destination (``user@name.domain`` gives ``name``)."""
    return target.rsplit("@", 1)[-1].split(".", 1)[0].casefold()


def read_host_lane_cap(host_name: str) -> int:
    """The lane cap of this host, as the lane host pool counts it: the settings store's lab host table row's
    ``cap``, else the host's cores over the pool overlay's cores per lane. Neither value lives here."""
    wanted = host_name.casefold()
    for row in resolve_lab_hosts_table().hosts:
        names = {row.name.casefold(), *(name.casefold() for name in row.hostnames)}
        names |= {_destination_host(t) for t in (row.target, *row.fallback_targets)}
        if wanted not in names:
            continue
        if row.cap is not None:
            return row.cap
        pool = load_structured_overlay(POOL_OVERLAY_ID, ModelLaneGuardCoresPerLane)
        return max(1, (os.cpu_count() or 1) // pool.cores_per_lane)
    raise ValueError(f"no lab host table row for {host_name!r}")


def running_lane_units(table: list[host.Proc], me: int) -> frozenset[str]:
    """The lane units running on this host: every unit with a lane guard process or a tagged process (an
    engine that outlived its lane's TERMINAL or its guard). A ``tests`` unit is not a lane. A starter still
    waiting for the lock (``python -m`` the start runtime) is not a guard process and is not counted."""
    lane_units: set[str] = set()
    test_units: set[str] = set()
    for proc in table:
        if proc.pid == me:
            continue
        if proc.tag and proc.tag.startswith("onexlane-"):
            lane_units.add(proc.tag)
        cmd = proc.cmd or ""
        if not _GUARD_PREFIX_RE.match(cmd):
            continue
        unit_match = _GUARD_UNIT_RE.search(cmd)
        if not unit_match:
            continue
        kind_match = _KIND_RE.search(cmd, unit_match.end())
        kind = kind_match.group(1) if kind_match else "lane"
        if kind == "tests":
            test_units.add(unit_match.group(1))
        else:
            lane_units.add(unit_match.group(1))
    return frozenset(lane_units - test_units)


def _own_folders(declared: list[str], lane: str, cwd: str) -> tuple[str, ...]:
    """The declared folders of one worker. One that is not a full path, names an unset variable or no lane, or
    holds the home folder is left out, so a worker is never measured on folders that are not its own."""
    home = os.path.realpath(os.path.expandvars("$HOME")) + os.sep
    own = [
        os.path.expandvars(path.replace("{cwd}", cwd).replace("{lane}", lane))
        for path in declared
        if lane or "{lane}" not in path
    ]
    return tuple(
        path
        for path in own
        if os.path.isabs(path)
        and "$" not in path
        and not home.startswith(os.path.realpath(path).rstrip(os.sep) + os.sep)
    )


def read_write_limit_env(unit: str, host_name: str, lane: str) -> dict[str, str]:
    """The environment that has the guard program hold this worker's folders to the write limit its host's row
    of the stored settings declares (OMN-28167). Empty when there is no row, which leaves the start as it was;
    empty too when the settings cannot be read, and one line then says so."""
    declared = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))["write_limit"]
    said: dict[str, object] = {"unit": unit, "host": host_name}
    extra: dict[str, str] = {}
    try:
        record = read_snapshot_overlay(
            declared["settings_overlay_id"],
            ModelLaneWriteLimitOverlay,
            os.path.expandvars(declared["store_snapshot_root"]),
        )
        row = record.hosts.get(host_name) if record else None
        if row is None:
            return extra
        request = ModelWriteLimitRequest(
            limit_bytes=row.max_bytes,
            paths=_own_folders(declared["own_paths"], lane, os.getcwd()),
            interval_s=declared["interval_s"],
        )
        extra[host.WRITE_LIMIT_ENV] = request.model_dump_json()
        said.update(limit_bytes=request.limit_bytes, paths=request.paths)
    except (StoreSnapshotUnusableError, OSError, ValueError) as exc:
        said["not_applied"] = type(exc).__name__
    sys.stderr.write(f"LANE-GUARD-WRITE-LIMIT {json.dumps(said, sort_keys=True)}\n")
    return extra


class HandlerLaneGuardUnit:
    def __init__(
        self,
        *,
        cap_reader: Callable[[str], int] = read_host_lane_cap,
        read_table: Callable[[], list[host.Proc]] = host.read_proc_table,
        spawn: Callable[..., Any] | None = None,
        lock_path: Path | None = None,
        write_limit_env: Callable[
            [str, str, str], Mapping[str, str]
        ] = read_write_limit_env,
    ) -> None:
        self._cap_reader = cap_reader
        self._write_limit_env = write_limit_env
        self._read_table = read_table
        self.spawn = spawn or subprocess.Popen
        self._lock_path = lock_path

    def handle(self, request: ModelLaneGuardUnitRequest) -> ModelLaneGuardUnitResult:
        unit = host.unit_name(request.lane, request.run_id)
        if request.operation is EnumLaneGuardOperation.START:
            return self._start(request, unit)
        if request.operation is EnumLaneGuardOperation.LIST:
            return ModelLaneGuardUnitResult(
                operation=request.operation, unit=unit, members=self._members(unit)
            )
        return self._stop(request, unit)

    def _refused(
        self, request: ModelLaneGuardUnitRequest, unit: str, why: str
    ) -> ModelLaneGuardUnitResult:
        return ModelLaneGuardUnitResult(
            operation=request.operation, unit=unit, refusal=why
        )

    def admit_and_spawn(
        self, unit: str, host_name: str, argv: list[str], **popen_kwargs: Any
    ) -> tuple[ModelLaneGuardUnitResult, Any]:
        """Count and start under one lock local to this host; the spawned process is None on a refusal.

        The spawn happens while the lock is held and returns after the exec, so the next starter reads this
        guard's command line in the process table.
        """
        lock_path = self._lock_path or host.state_dir() / "admission.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)

        def answer(**fields: Any) -> ModelLaneGuardUnitResult:
            return ModelLaneGuardUnitResult(
                operation=EnumLaneGuardOperation.START, unit=unit, **fields
            )

        # Closing the file releases the lock.
        with lock_path.open("a", encoding="utf-8") as lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_EX)
            try:
                cap = self._cap_reader(host_name)
            except Exception as exc:
                why = f"HOST-LANE-CAP-UNREAD {host_name}: {type(exc).__name__}; {unit} not started"
                return answer(refusal=why, refusal_code="host_lane_cap_unread"), None
            running = tuple(
                sorted(running_lane_units(self._read_table(), os.getpid()) - {unit})
            )
            if len(running) >= cap:
                why = f"HOST-LANE-CAP {host_name}: {len(running)} running lane units, cap {cap}; {unit} not started"
                return answer(
                    refusal=why,
                    refusal_code="host_lane_cap",
                    running_units=running,
                    lane_cap=cap,
                ), None
            lane = _flag_value(argv, "--lane") or ""
            limited = self._write_limit_env(unit, host_name, lane)
            if limited:
                popen_kwargs["env"] = {**process_environment(), **limited}
            proc = self.spawn(argv, **popen_kwargs)
            return answer(
                started_pid=proc.pid, running_units=running, lane_cap=cap
            ), proc

    def _start(
        self, request: ModelLaneGuardUnitRequest, unit: str
    ) -> ModelLaneGuardUnitResult:
        if not request.command:
            return self._refused(request, unit, "start needs a command")
        runtime_s = request.timeout_s + host.GRACE_S
        try:
            mem = (
                host.parse_size(request.mem_max)
                if request.mem_max
                else host.DEFAULT_MEM_BYTES
            )
            limits = host.Limits(
                runtime_s,
                mem,
                request.cpu_quota or host.DEFAULT_CPU_PCT,
                kind=request.kind,
            )
        except ValueError as exc:
            return self._refused(request, unit, str(exc))
        record_flags: list[str] = []
        if request.end_record is not None:
            record = request.end_record
            record_flags = [
                "--record-dir",
                record.record_dir,
                "--worktrees-dir",
                record.worktrees_dir,
                "--git-timeout-s",
                str(record.git_timeout_s),
                "--max-trees",
                str(record.max_trees),
            ]
        argv = [
            sys.executable,
            str(HOST_PROGRAM),
            "run",
            "--unit",
            unit,
            "--lane",
            request.lane,
            "--runtime-s",
            str(limits.runtime_s),
            "--mem-bytes",
            str(limits.mem_bytes),
            "--cpu-pct",
            str(limits.cpu_pct),
            "--tasks-max",
            str(limits.tasks_max),
            "--kind",
            limits.kind,
            *record_flags,
            "--",
            *request.command,
        ]
        detached: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "start_new_session": True,
        }
        if limits.kind == "lane":
            name = request.host_name or local_host_short_name()
            return self.admit_and_spawn(unit, name, argv, **detached)[0]
        proc = self.spawn(argv, **detached)
        return ModelLaneGuardUnitResult(
            operation=request.operation, unit=unit, started_pid=proc.pid
        )

    def _members(self, unit: str) -> tuple[ModelLaneGuardMember, ...]:
        me = os.getpid()
        return tuple(
            ModelLaneGuardMember(
                pid=p.pid, age_s=int(p.age_s), rss_kb=p.rss_kb, cmd=p.cmd[:160]
            )
            for p in host.read_proc_table()
            if p.tag == unit and p.pid != me
        )

    def _stop(
        self, request: ModelLaneGuardUnitRequest, unit: str
    ) -> ModelLaneGuardUnitResult:
        reaped = host.reap_unit(unit)
        killed = reaped["killed"]
        killed_members = tuple(
            ModelLaneGuardMember(
                pid=int(k["pid"]),
                age_s=int(k["age_s"]),
                rss_kb=int(k["rss_kb"]),
                cmd=str(k["cmd"]),
            )
            for k in (killed if isinstance(killed, list) else [])
        )
        members = self._members(unit)
        for _ in range(CONFIRM_ATTEMPTS):
            if not members:
                break
            time.sleep(CONFIRM_INTERVAL_S)
            members = self._members(unit)
        return ModelLaneGuardUnitResult(
            operation=request.operation,
            unit=unit,
            members=members,
            killed=killed_members,
            systemd_stopped=bool(reaped["systemd_stopped"]),
            confirmed_empty=not members,
        )


def _flag_value(words: list[str], flag: str) -> str | None:
    """The word after ``flag``, as the guard program's ``run`` flags are written."""
    return next((v for f, v in pairwise(words) if f == flag), None)


def main(
    argv: list[str] | None = None, handler: HandlerLaneGuardUnit | None = None
) -> int:
    """The launcher's foreground start: ``[--host-name H] run <the guard program's run flags> -- <command>``.

    The guard program runs with this process's streams, environment and process group, and its exit code is
    returned. At or over the host's cap nothing starts: one ``LANE-GUARD-REFUSED`` line and exit 75
    (``EX_TEMPFAIL``, the launcher's no-host answer).
    """
    words = list(sys.argv[1:] if argv is None else argv)
    at = words.index("run") if "run" in words else len(words)
    run_words = words[at:]
    split = run_words.index("--") if "--" in run_words else len(run_words)
    flags = run_words[:split]
    unit = _flag_value(flags, "--unit")
    if unit is None:
        sys.stderr.write(
            "usage: [--host-name H] run --unit <unit> <guard run flags> -- <command>\n"
        )
        return host.EXIT_USAGE
    host_name = _flag_value(words[:at], "--host-name") or local_host_short_name()
    guard = [sys.executable, str(HOST_PROGRAM), *run_words]
    active = handler or HandlerLaneGuardUnit()
    if (_flag_value(flags, "--kind") or "lane") != "lane":
        proc = active.spawn(guard)
    else:
        result, proc = active.admit_and_spawn(unit, host_name, guard)
        if proc is None:
            refused = {
                "code": result.refusal_code,
                "unit": unit,
                "host": host_name,
                "running": list(result.running_units),
                "cap": result.lane_cap,
                "message": result.refusal,
            }
            sys.stderr.write(
                f"LANE-GUARD-REFUSED {json.dumps(refused, sort_keys=True)}\n"
            )
            return os.EX_TEMPFAIL
    forwarded = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)
    previous = {
        sig: signal.signal(sig, lambda signum, _frame: proc.send_signal(signum))
        for sig in forwarded
    }
    try:
        return host.end_exit_code(proc.wait())
    finally:
        for sig, old in previous.items():
            signal.signal(sig, old)
