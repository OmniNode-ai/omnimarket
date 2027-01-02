# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Render and install launchd or systemd registry_module_tick units, with a project path override.

A registry_module_tick unit runs ``uv run --frozen --python <brew python> --project <project> python -m <module>`` on a timer. The project is the
canonical registry clone unless the unit contract declares ``project_path_override`` and the request names a checkout:
then the rendered unit runs that checkout, so a fix installs from its branch without waiting for a merge. The checkout
must be clean (the installed code equals its revision) and carry the unit's entry file. The revision the unit runs is
read from the checkout and written to the unit's install record. A unit whose contract says ``platform: systemd``
renders a user service and timer for a Linux pool host instead of a plist (OMN-22878).
"""

from __future__ import annotations

import difflib
import fcntl
import hashlib
import json
import os
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

import yaml

from omnimarket.handlers.lock_environment import (
    ensure_environment,
    environment_fingerprint,
)
from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.handlers.overlay_keys import resolve_lab_hosts_table
from omnimarket.handlers.rules_overlay_root_declared import declared_overlay_root
from omnimarket.handlers.rules_unit_roots import (
    UnitProjectWorktreeError,
    UnitRootPinnedError,
    UnitRootRefusedError,
    pinned_plugin_cache_version,
    under_branch_installs,
    under_worktrees,
)
from omnimarket.handlers.scm.scm_branch_checkout import (
    checkout_path,
    default_expiry,
    make_checkout,
    pushed_revision,
    require_entry_file,
)
from omnimarket.models.overlay_keys import ModelLabHostsTable
from omnimarket.nodes.node_host_installer_registry_units.handlers.agent_wake_unit import (
    run_agent_wake,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.branch_install_prune import (
    process_texts,
    prune_branch_installs,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.dev_host_unit import (
    Applier,
    bootstrap_apply,
    run_dev_host_config,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.installed_inputs import (
    with_installed_inputs,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.node_schedule_unit import (
    default_overlay,
    run_node_schedule,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.required_inputs import (
    missing_required_inputs,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.serve_front_unit import (
    run_serve_fronts,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.watcher_state_sync_unit import (
    run_state_sync,
)
from omnimarket.nodes.node_host_installer_registry_units.models.model_registry_units import (
    ModelCopiedUnitPayload,
    ModelRegistryUnitsRequest,
    ModelRegistryUnitsResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import ModelLabAlarmOverlay

NODE_DIR = Path(__file__).resolve().parents[1]

# The previous install of a unit, kept one level deep so a rollback can put it back (OMN-24108). An install that replaces a
# unit's files first copies each of them to <state>/<unit>.previous/ with a manifest naming where each came from and whether it
# existed; a rollback copies them back, or removes the unit's files when the install was the first. One level only.
MANIFEST = "manifest.json"
KEPT_SUFFIX = ".previous"


def fill_placeholders(node: Any, values: dict[str, str], unit: str) -> Any:
    """``node`` with every ``{name}`` of ``values`` filled, in strings, lists and mappings; a placeholder left over is refused.

    The one filler of a unit's declared configuration (``config_file``) and declared files (``declared_files``): a
    document is never written with a hole in it.
    """
    if isinstance(node, str):
        for key, value in values.items():
            node = node.replace("{" + key + "}", value)
        left = PLACEHOLDER.search(node)
        if left is not None:
            raise ValueError(
                f"the {unit} configuration names {left.group(0)}, which this request does not set "
                "(name it as a request input, export its environment variable, or reinstall once with it)"
            )
        return node
    if isinstance(node, list):
        return [fill_placeholders(item, values, unit) for item in node]
    if isinstance(node, dict):
        return {
            str(key): fill_placeholders(item, values, unit)
            for key, item in node.items()
        }
    return node


class NoPreviousInstallError(ValueError):
    """A rollback was asked for a unit that has no kept previous install."""


def kept_directory(state: Path, unit: str) -> Path:
    return state / f"{unit}{KEPT_SUFFIX}"


def keep_previous(state: Path, unit: str, targets: dict[str, Path]) -> Path:
    """Copy each target that exists to the unit's kept directory, replacing any earlier kept copy."""
    kept = kept_directory(state, unit)
    shutil.rmtree(kept, ignore_errors=True)
    kept.mkdir(parents=True)
    manifest: dict[str, dict[str, object]] = {}
    for key, target in targets.items():
        present = target.exists()
        manifest[key] = {"target": str(target), "present": present}
        if not present:
            continue
        if target.is_dir():
            shutil.copytree(target, kept / key, symlinks=True)
        else:
            shutil.copy2(target, kept / key)
    (kept / MANIFEST).write_text(
        json.dumps(manifest, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    return kept


def read_previous(state: Path, unit: str) -> tuple[Path, dict[str, dict[str, object]]]:
    kept = kept_directory(state, unit)
    manifest = kept / MANIFEST
    if not manifest.is_file():
        raise NoPreviousInstallError(
            f"no previous install of {unit} is kept under {kept}; nothing to roll back "
            "(an install keeps the files it replaces, one level deep, and a rollback uses them up)"
        )
    return kept, json.loads(manifest.read_text(encoding="utf-8"))


def restore_previous(kept: Path, manifest: dict[str, dict[str, object]]) -> list[str]:
    """Put each kept file back where it came from; remove the ones the unit did not have. Returns what was done."""
    done: list[str] = []
    for key, row in sorted(manifest.items()):
        target = Path(str(row["target"]))
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
        else:
            target.unlink(missing_ok=True)
        if row["present"]:
            target.parent.mkdir(parents=True, exist_ok=True)
            source = kept / key
            if source.is_dir():
                shutil.copytree(source, target, symlinks=True)
            else:
                shutil.copy2(source, target)
            done.append(f"restored {target}")
        else:
            done.append(
                f"removed {target} (the install that was rolled back was the first)"
            )
    shutil.rmtree(kept)
    return done


def retired_unit(record: Path) -> str:
    """The unit the install recorded at ``record`` retired, empty when there is no record or it retired none."""
    try:
        recorded = json.loads(record.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ""
    return str(recorded.get("retired_unit", ""))


STALE_INTERVALS = 3
# The service types a systemd registry unit may declare: a timer-fired tick (the default) or a long-running service.
SERVICE_TYPES = ("oneshot", "simple")
# The ExecCondition program of state_writer_condition: argv is the state JSON file and the freshness bar in seconds.
# Exit 0 only where last_tick is younger than the bar; anything else, an error included, exits 1.
# Standard library only, so it runs on the host interpreter before any project environment.
STATE_WRITER_PROGRAM = (
    "import datetime as d, json, sys; "
    "data = json.load(open(sys.argv[1])); "
    "stamp = d.datetime.fromisoformat(str(data['last_tick']).replace('Z', '+00:00')); "
    "stamp.tzinfo is not None or sys.exit(1); "
    "sys.exit(int((d.datetime.now(d.timezone.utc) - stamp).total_seconds() >= int(sys.argv[2])))"
)
PLACEHOLDER = re.compile(r"\{[a-z_]+\}")
NAME = re.compile(r"^[A-Z_][A-Z0-9_]*$")
# The modes that change what the host runs. A dry-run, a status read and a kickstart change nothing, so they never take the lock.
LOCKED_MODES = frozenset({"install", "uninstall", "rollback"})
EXIT_INSTALL_IN_PROGRESS = 75
# After an unit is unloaded, how long the install waits for a tick still holding the unit's tick lock to end by itself, then
# how long it waits after TERM before it sends KILL (OMN-23349).
TICK_GRACE_S = 30.0
TICK_TERM_WAIT_S = 10.0
TICK_POLL_S = 0.1


class InstallInProgressError(RuntimeError):
    """Another install or uninstall of the same unit holds the unit's lock."""


def interpreter_present(path: str) -> bool:
    return os.path.isfile(path) and os.access(path, os.X_OK)


def read_command_executable(command: str) -> bool:
    """Whether the first word of a ledger read command is an executable file on this host."""
    words = command.split()
    return bool(words) and os.path.isfile(words[0]) and os.access(words[0], os.X_OK)


def host_platform() -> str:
    """The platform this host's scheduler belongs to: ``darwin`` for the Mac's launchd, ``linux`` for a lab host's systemd."""
    return "darwin" if sys.platform == "darwin" else "linux"


def for_host_platform(unit: dict[str, Any]) -> dict[str, Any]:
    """The unit as this host installs it.

    A unit declared for launchd may carry a ``systemd`` block: the fields a Linux host installs differently (``label``,
    ``template``, ``timer_template``, ``schedule``, ``interpreter_candidates``). On a Linux host the block replaces those fields and the
    unit becomes ``platform: systemd``; every other field (module, environment, configuration, state) is the one
    declaration both platforms share. On the Mac, and for a unit with no block, the unit is returned unchanged.
    """
    declared = unit.get("systemd")
    if not declared or host_platform() != "linux":
        return unit
    resolved = {
        key: value
        for key, value in unit.items()
        if key not in ("systemd", "run_timeout_s")
    }
    resolved.update(declared)
    resolved["platform"] = "systemd"
    return resolved


Runner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


def run_command(argv: list[str]) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    try:
        return subprocess.run(
            argv, capture_output=True, text=True, env=env, check=False, timeout=600
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(argv, 127, "", str(exc))


# launchd's ProcessType of a tick unit that declares none: Standard; Background (opt-in) clamps CPU and disk.
DEFAULT_PROCESS_TYPE = "Standard"
PROCESS_TYPES = frozenset({"Background", "Standard", "Adaptive", "Interactive"})
# launchd has no run limit for a StartInterval job, so a hung run holds the job and no tick follows (the overlay store
# refresh hung 40 minutes at 0% CPU on 2026-11-06 and the alarm opened a missed-interval episode). A unit that declares
# run_timeout_s runs under this wrapper: it puts the command in its own process group, ends the whole group with TERM
# and then KILL when the limit passes, and exits 124 so the job-exit alarm reads a failed exit instead of silence. The
# command's own group is outside the job's, so the TERM launchd sends the wrapper at bootout would not reach it: the
# wrapper ends the group on TERM, INT and HUP too (exit 128 plus the signal), or an unload leaves the run orphaned beside the next
# install's (a job-log filler tick ran 4 h 12 min that way, OMN-23349).
TIMEOUT_PROGRAM = (
    "my $limit = shift; my $pid = fork(); defined $pid or exit 71; "
    "if (!$pid) { setpgrp(0, 0); exec @ARGV; exit 127 } "
    "my $end = sub { my $code = shift; kill 'TERM', -$pid; "
    "for (1 .. 50) { select(undef, undef, undef, 0.1); waitpid($pid, 1); kill(0, -$pid) or last } "
    "kill 'KILL', -$pid; exit $code }; "
    "$SIG{ALRM} = sub { $end->(124) }; "
    "my %n = (TERM => 15, INT => 2, HUP => 1); $SIG{$_} = sub { $end->(128 + $n{$_[0]}) } for keys %n; "
    "alarm $limit; waitpid($pid, 0); "
    "exit($? & 127 ? 128 + ($? & 127) : $? >> 8)"
)
TIMEOUT_INTERPRETER = "/usr/bin/perl"
# The start check of a unit that declares no probe_argv: the module's own help request (what every unit was checked with).
DEFAULT_START_CHECK_ARGV = ("--help",)


def load_units(contract_path: Path | None = None) -> dict[str, dict[str, Any]]:
    """The ``units`` table of this node's contract."""
    document = yaml.safe_load(
        (contract_path or NODE_DIR / "contract.yaml").read_text(encoding="utf-8")
    )
    return {
        str(name): dict(unit) for name, unit in (document.get("units") or {}).items()
    }


def default_hosts() -> ModelLabHostsTable:
    """The lab host table the installing shell's overlay roots serve (looked up at call time)."""
    return resolve_lab_hosts_table()


def _carries(source: Path, module: str) -> bool:
    path = source.joinpath(*module.split("."))
    return path.is_dir() or path.with_suffix(".py").is_file()


def load_environment_extras(contract_path: Path | None = None) -> list[str]:
    """The optional dependency groups every built unit environment carries (contract ``environment.extras``)."""
    document = yaml.safe_load(
        (contract_path or NODE_DIR / "contract.yaml").read_text(encoding="utf-8")
    )
    return [str(name) for name in (document.get("environment") or {}).get("extras", [])]


def load_extra_branch_revisions(contract_path: Path | None = None) -> int:
    """The number of unnamed branch-install revisions this node's contract declares an install keeps."""
    document = yaml.safe_load(
        (contract_path or NODE_DIR / "contract.yaml").read_text(encoding="utf-8")
    )
    return int(document["branch_installs"]["extra_revisions_kept"])


SECONDS_PER_DAY = 86400


class HandlerRegistryUnits:
    """``handle(request) -> result``. ``run`` runs one command; tests inject it."""

    def __init__(
        self,
        run: Runner = run_command,
        units: dict[str, dict[str, Any]] | None = None,
        hosts: Callable[[], ModelLabHostsTable] | None = None,
        schedule_overlay: Callable[[], ModelLabAlarmOverlay] | None = None,
        apply: Applier = bootstrap_apply,
    ) -> None:
        self.run = run
        self.apply = apply
        self.schedule_overlay = (
            schedule_overlay if schedule_overlay is not None else default_overlay
        )
        self.units = units if units is not None else load_units()
        self.hosts = hosts if hosts is not None else default_hosts

    def overlays_root(self, request: ModelRegistryUnitsRequest) -> str:
        host = (
            request.host_name
            or request.ledger_host_name
            or os.environ.get("ONEX_LEDGER_HOST_NAME", "").strip()
        )
        if not host:
            raise ValueError(
                "{overlays_root}: the install needs host_name (or ledger_host_name / ONEX_LEDGER_HOST_NAME) "
                "to resolve it, or a path override of the variable"
            )
        try:
            table = self.hosts()
        except NodeOverlayError as exc:
            raise ValueError(
                f"{{overlays_root}}: the lab host table cannot be read: {exc}"
            ) from exc
        document = table.model_dump(mode="json")
        declared = declared_overlay_root(document, host, Path(request.registry_root))
        return os.path.normpath(str(declared))

    def host_table_ledger_path(self, request: ModelRegistryUnitsRequest) -> str:
        """The ledger the install reads when the request and the shell name no ledger path.

        An install that names no ledger path, in the request or the shell, reads the ledger
        the lab host table's row for the host declares (OMN-24406, ported from the frozen
        internal installer change, OMN-23598). The host is the request's host_name, else
        its ledger_host_name, else the shell's ONEX_LEDGER_HOST_NAME. A row that declares no
        ledger path, or a host the table does not list, yields '' and the install refuses as
        before; a declared path under $OMNI_HOME/ fills against the request's registry root,
        and any other declared value is the path as declared.
        """
        host = (
            request.host_name
            or request.ledger_host_name
            or os.environ.get("ONEX_LEDGER_HOST_NAME", "").strip()
        )
        if not host:
            return ""
        try:
            table = self.hosts()
        except NodeOverlayError as exc:
            raise ValueError(f"the lab host table cannot be read: {exc}") from exc
        declared = next(
            (row.ledger_path for row in table.hosts if row.name == host), None
        )
        if not declared:
            return ""
        if declared.startswith("$OMNI_HOME/"):
            return str(
                Path(request.registry_root) / declared.removeprefix("$OMNI_HOME/")
            )
        return declared

    def handle(self, request: ModelRegistryUnitsRequest) -> ModelRegistryUnitsResult:
        unit = self.units.get(request.unit)
        if unit is None:
            return self.result(
                request, 2, error=f"{request.unit} is not a unit of this node\n"
            )
        unit = for_host_platform(unit)
        if request.plan_verb is not None:
            verb = request.plan_verb
            plan_text = (
                f"dry-run: would {verb} {request.unit} "
                f"({unit['label']}, {unit['platform']}); "
                "nothing was written, loaded, unloaded or run\n"
            )
            return self.result(request, 0, out=plan_text)
        if request.mode in ("dry-run", "install") or (
            request.mode == "status" and unit.get("exec_condition_state_writer")
        ):
            request = with_installed_inputs(request, unit)
        try:
            with self.install_lock(request, unit):
                if request.branch:
                    self.refuse_branch(request, unit)
                if unit.get("kind") == "copied_tree":
                    return self.copied_unit(request, unit)
                if unit.get("kind") == "dev_host_config":
                    return run_dev_host_config(
                        request,
                        unit,
                        environment=self.environment(request, unit),
                        apply=self.apply,
                    )
                if unit.get("kind") == "tailnet_serve_fronts":
                    return run_serve_fronts(
                        request, unit, run=lambda command: self.run(list(command))
                    )
                if unit.get("kind") == "watcher_state_sync":
                    return run_state_sync(
                        request, unit, run=lambda command: self.run(list(command))
                    )
                if unit.get("kind") == "node_schedule":
                    return run_node_schedule(
                        request,
                        unit,
                        run=lambda command: self.run(list(command)),
                        overlay_root=self.overlays_root,
                        overlay=self.schedule_overlay,
                    )
                if request.branch:
                    planned = self.branch_checkout(request, unit)
                    if isinstance(planned, ModelRegistryUnitsResult):
                        return planned
                    request = planned
                if unit.get("kind") == "agent_wake_units":
                    project, _ = self.project_for(request, unit)
                    done = run_agent_wake(
                        request,
                        unit,
                        run=lambda command: self.run(list(command)),
                        project=project,
                    )
                elif unit.get("platform") == "systemd":
                    done = self.dispatch_systemd(request, unit)
                else:
                    done = self.dispatch(request, unit)
                return self.after_install(request, done)
        except InstallInProgressError as exc:
            return self.result(request, EXIT_INSTALL_IN_PROGRESS, error=f"{exc}\n")
        except (OSError, ValueError) as exc:
            return self.result(request, 1, error=f"{exc}\n")

    def after_install(
        self, request: ModelRegistryUnitsRequest, result: ModelRegistryUnitsResult
    ) -> ModelRegistryUnitsResult:
        """After a successful install, remove the unit's superseded branch-install revision folders."""
        if request.mode != "install" or result.status != "success":
            return result
        root = Path(request.registry_root)
        states = {entry for entry in (root / ".onex_state").glob("*") if entry.is_dir()}
        states |= {
            root / str(declared["state_directory"])
            for declared in self.units.values()
            if declared.get("state_directory")
        }
        removed = prune_branch_installs(
            registry_root=root,
            home=Path(request.home),
            unit=request.unit,
            installed=Path(result.project),
            state_directories=sorted(states),
            extra_revisions=load_extra_branch_revisions(),
            run=self.run,
        )
        return result.model_copy(update={"stdout": result.stdout + removed})

    @contextmanager
    def install_lock(
        self, request: ModelRegistryUnitsRequest, unit: dict[str, Any]
    ) -> Iterator[None]:
        """Hold the unit's lock for an install or uninstall; a second one is refused, never queued.

        The lock is an advisory ``flock`` on a file in the unit's state directory, so the kernel drops it when the
        holder ends, fails or dies and a stale lock cannot block the next install. The file names the holder.
        """
        if request.mode not in LOCKED_MODES:
            yield
            return
        state = Path(request.registry_root) / str(unit["state_directory"])
        state.mkdir(parents=True, exist_ok=True)
        path = state / f"{request.unit}.install.lock"
        with path.open("a+", encoding="utf-8") as handle:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                handle.seek(0)
                holder = handle.read().strip() or "a holder that wrote no record"
                raise InstallInProgressError(
                    f"INSTALL-IN-PROGRESS: another {request.unit} install holds {path} ({holder}); "
                    "this request changed nothing, ask the lane that owns the unit's installs"
                ) from None
            handle.seek(0)
            handle.truncate()
            handle.write(
                f"pid={os.getpid()} mode={request.mode} project={request.project_path or request.branch or 'canonical'} "
                f"since={datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')}\n"
            )
            handle.flush()
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    # ------------------------------------------------------------------ a tick the unload left running

    def signal(self, pid: int, sig: int) -> None:
        """Send a signal to a tick's process; a process already gone is not an error."""
        with suppress(ProcessLookupError):
            os.kill(pid, sig)

    @staticmethod
    def tick_holder(lock: Path) -> int | None:
        """The pid a live tick wrote in the lock it holds (0 when it wrote none), or None when the lock is free."""
        if not lock.is_file():
            return None
        with lock.open("a+", encoding="utf-8") as handle:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                handle.seek(0)
                match = re.match(r"pid=(\d+)", handle.read())
                return int(match.group(1)) if match else 0
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        return None

    def wait_released(self, lock: Path, seconds: float) -> bool:
        deadline = time.monotonic() + seconds
        while self.tick_holder(lock) is not None:
            if time.monotonic() >= deadline:
                return False
            time.sleep(TICK_POLL_S)
        return True

    def stop_running_tick(
        self, unit: dict[str, Any], request: ModelRegistryUnitsRequest
    ) -> str:
        """After the unit is unloaded, wait for a tick still holding its tick lock, then stop it.

        A unit that declares ``tick_lock_file`` has a tick that holds that file, in the directory of its evidence
        file, for as long as it runs. The wait is the tick's own chance to end; past it the tick the lock names gets
        TERM, then KILL. A tick that outlives both refuses the install: loading the next unit beside it would put two
        ticks on one state directory.
        """
        name = unit.get("tick_lock_file")
        if not name:
            return ""
        lock = (Path(request.home) / str(unit["evidence_file"])).parent / str(name)
        if self.tick_holder(lock) is None:
            return ""
        if self.wait_released(lock, TICK_GRACE_S):
            return f"waited for the running tick holding {lock} to end\n"
        holder = self.tick_holder(lock)
        if holder is None:
            return f"waited for the running tick holding {lock} to end\n"
        if holder:
            for sig, wait in (
                (signal.SIGTERM, TICK_TERM_WAIT_S),
                (signal.SIGKILL, TICK_TERM_WAIT_S),
            ):
                self.signal(holder, sig)
                if self.wait_released(lock, wait):
                    return f"stopped the running tick (pid {holder}) holding {lock}\n"
        raise ValueError(
            f"the running {unit['label']} tick (pid {holder or 'unknown'}) holds {lock} and did not stop; "
            f"{unit['label']} was not loaded"
        )

    # ------------------------------------------------------------------ plan

    def interpreter_for(self, unit: dict[str, Any]) -> str:
        """The first declared interpreter that exists on this host; the unit is refused when none does."""
        candidates = [str(c) for c in unit.get("interpreter_candidates") or []]
        if not candidates:
            raise ValueError(f"{unit['label']} declares no interpreter_candidates")
        for candidate in candidates:
            if interpreter_present(candidate):
                return candidate
        raise ValueError(
            f"none of the interpreters {candidates} exists on this host; {unit['label']} needs the brew python "
            "(a uv-managed one never gets the macOS Local Network grant)"
        )

    def project_for(
        self, request: ModelRegistryUnitsRequest, unit: dict[str, Any]
    ) -> tuple[Path, bool]:
        """The project the unit runs and whether it is the canonical clone; the override is refused when undeclared."""
        canonical = Path(request.registry_root) / str(unit["registry_project"])
        if not request.project_path:
            return canonical, True
        if not unit.get("project_path_override"):
            raise ValueError(f"{request.unit} declares no project path override")
        project = Path(request.project_path)
        if not project.is_absolute():
            raise ValueError(
                f"project_path {request.project_path!r} is not an absolute path"
            )
        # OMN-26549: a unit that runs a worktree dies when the worktree is removed (uv exits 2 on every fire).
        # A branch install with no declared expiry goes the same way. The installer's own --branch checkout carries
        # one, which the host reconcile honours (OMN-22171), so it is not refused.
        if under_worktrees(str(project)) or (
            under_branch_installs(str(project))
            and not request.branch_install_expires_at
        ):
            raise UnitRootRefusedError(request.unit, [str(project)])
        # A lane's tree outside omni_worktrees (a remote lane's run directory) is removed the same way: the
        # silent-failure alarm unit on a lab host died on 2026-11-16 from one, so git is asked, not the path.
        if self.is_linked_worktree(project):
            raise UnitProjectWorktreeError(request.unit, str(project))
        return project, project.resolve() == canonical.resolve()

    @staticmethod
    def refuse_branch(request: ModelRegistryUnitsRequest, unit: dict[str, Any]) -> None:
        if not unit.get("project_path_override"):
            raise ValueError(f"{request.unit} declares no project path override")
        if request.mode not in ("dry-run", "install"):
            raise ValueError(
                f"branch applies to install or dry-run, not {request.mode}; the install record names the checkout"
            )

    def branch_checkout(
        self, request: ModelRegistryUnitsRequest, unit: dict[str, Any]
    ) -> ModelRegistryUnitsRequest | ModelRegistryUnitsResult:
        """The request with ``branch`` turned into the installer's own checkout; a dry run returns its plan."""
        root = Path(request.registry_root)
        source = root / str(unit["registry_project"])
        revision = pushed_revision(
            self.run, source, request.branch, request.expected_revision
        )
        require_entry_file(self.run, source, revision, str(unit["entry_file"]))
        target = checkout_path(
            root, request.unit, str(unit["registry_project"]), revision
        )
        if request.mode == "dry-run":
            return self.result(
                request,
                0,
                out=f"dry-run: would check out origin/{request.branch} at {revision} into {target} and install "
                f"{request.unit} from it; nothing was written\n",
                project=target,
                revision=revision,
                canonical=False,
            )
        make_checkout(self.run, source, target, revision)
        return request.model_copy(
            update={
                "project_path": str(target),
                "expected_revision": revision,
                "branch_install_expires_at": request.branch_install_expires_at
                or default_expiry(),
            }
        )

    def is_linked_worktree(self, project: Path) -> bool:
        """True when ``project`` is a linked worktree: its git directory is not the common one of its repository.

        A path that is not a git checkout is not one; ``checkout_revision`` refuses it with its own reason.
        """
        found = self.run(
            [
                "git",
                "-C",
                str(project),
                "rev-parse",
                "--path-format=absolute",
                "--git-dir",
                "--git-common-dir",
            ]
        )
        directories = found.stdout.split()
        return (
            found.returncode == 0
            and len(directories) == 2
            and Path(directories[0]).resolve() != Path(directories[1]).resolve()
        )

    def checkout_revision(
        self, project: Path, unit: dict[str, Any], expected: str
    ) -> str:
        """The commit ``project`` is at; it must be a clean checkout that carries the entry file and is at ``expected``."""
        head = self.run(["git", "-C", str(project), "rev-parse", "HEAD"])
        if head.returncode:
            raise ValueError(f"{project} is not a git checkout: {head.stderr.strip()}")
        revision = head.stdout.strip()
        dirty = self.run(["git", "-C", str(project), "status", "--porcelain"])
        if dirty.returncode or dirty.stdout.strip():
            first = dirty.stdout.strip().splitlines()[:1] or [dirty.stderr.strip()]
            raise ValueError(
                f"{project} is not clean ({first[0]}); an installed checkout must equal its revision"
            )
        if expected and not revision.startswith(expected):
            raise ValueError(
                f"{project} is at {revision}, not the expected revision {expected}"
            )
        entry = project / str(unit["entry_file"])
        if not entry.is_file():
            raise ValueError(
                f"{entry} is absent: {project} does not carry {unit['module']}"
            )
        return revision

    def environment(
        self, request: ModelRegistryUnitsRequest, unit: dict[str, Any]
    ) -> dict[str, str]:
        declared: dict[str, Any] = {}
        donor = unit.get("environment_from")
        if donor is not None:
            if donor not in self.units:
                raise ValueError(
                    f"{request.unit} takes its environment from {donor!r}, which is not a declared unit"
                )
            declared.update(self.units[donor].get("environment") or {})
        declared.update(unit.get("environment") or {})
        values = {"home": request.home, "registry_root": request.registry_root}
        if request.workspace_config_root:
            values["workspace_config_root"] = request.workspace_config_root
        for key in ("plans_path", "marketplace_root", "host_name"):
            if getattr(request, key):
                values[key] = getattr(request, key)
        ledger_host = request.ledger_host_name.strip()
        if ledger_host:
            values["ledger_host_name"] = ledger_host
        elif any("{ledger_host_name}" in str(t) for t in declared.values()):
            raise ValueError(
                "{ledger_host_name}: the install needs ledger_host_name (the row's ONEX_LEDGER_HOST_NAME input) to resolve it"
            )
        needs = any(
            "{overlays_root}" in str(t) and name not in request.path_overrides
            for name, t in declared.items()
        )
        if needs:
            values["overlays_root"] = self.overlays_root(request)
        allowed = {str(n) for n in unit.get("environment_path_overrides") or []}
        for name in request.path_overrides:
            if name not in allowed:
                raise ValueError(
                    f"{name} is not a path override {request.unit} declares"
                )
        filled: dict[str, str] = {}
        for name, template in declared.items():
            if not NAME.match(str(name)):
                raise ValueError(f"invalid unit environment name {name!r}")
            text = str(template)
            for key, value in values.items():
                text = text.replace("{" + key + "}", value)
            left = PLACEHOLDER.search(text)
            if left is not None and name not in request.path_overrides:
                raise ValueError(
                    f"{name} names {left.group(0)}, which this request does not set"
                )
            filled[str(name)] = request.path_overrides.get(str(name), text)
        # A root listed under environment_prepend_roots is read before the declared roots, one under
        # environment_append_roots after them (OMN-26097: the host's snapshot of the settings store answers before the
        # bootstrap root for a unit whose overlay that root also holds, so a store value wins over the bootstrap default).
        for key_name, verb, first in (
            ("environment_append_roots", "appends", False),
            ("environment_prepend_roots", "prepends", True),
        ):
            for name, roots in (unit.get(key_name) or {}).items():
                if str(name) not in filled:
                    raise ValueError(
                        f"{request.unit} {verb} roots to {name}, which it does not declare"
                    )
                if str(name) in request.path_overrides:
                    continue
                added: list[str] = []
                for root in roots:
                    text = str(root)
                    for key, value in values.items():
                        text = text.replace("{" + key + "}", value)
                    left = PLACEHOLDER.search(text)
                    if left is not None:
                        raise ValueError(
                            f"{name} {verb} {left.group(0)}, which this request does not set"
                        )
                    added.append(text)
                parts = (
                    [*added, filled[str(name)]]
                    if first
                    else [filled[str(name)], *added]
                )
                filled[str(name)] = os.pathsep.join(parts)
        for name, field in (unit.get("environment_inputs") or {}).items():
            if not NAME.fullmatch(str(name)):
                raise ValueError(f"invalid unit environment name {name!r}")
            supplied = (
                str(getattr(request, str(field))).strip()
                or os.environ.get(str(name), "").strip()
            )
            if not supplied and str(field) == "ledger_path":
                supplied = self.host_table_ledger_path(request)
            if supplied:
                filled[str(name)] = supplied
        read_command = request.ledger_read_command.strip()
        if (
            read_command
            and request.mode in ("dry-run", "install")
            and not read_command_executable(read_command)
        ):
            raise ValueError(
                f"ledger_read_command {read_command!r}: its first word is not an executable file on this host"
            )
        for name in unit.get("environment_refuse_worktree_paths") or []:
            offending = [
                entry
                for entry in filled.get(str(name), "").split(os.pathsep)
                if under_worktrees(entry)
            ]
            if offending:
                raise UnitRootRefusedError(request.unit, offending)
            # OMN-22809: the same variables never pin a plugin version either (the plugin is named through
            # {marketplace_root}); an old copy of a node's overlay in a versioned cache folder would answer.
            pinned = [
                entry
                for entry in filled.get(str(name), "").split(os.pathsep)
                if pinned_plugin_cache_version(entry) is not None
            ]
            if pinned:
                raise UnitRootPinnedError(request.unit, pinned)
        if request.mode == "install":
            for name in unit.get("directory_environment_inputs") or []:
                value = filled.get(str(name), "")
                if value and not Path(value).is_dir():
                    raise ValueError(
                        f"{name} {value!r} is not an existing directory: create the folder or leave the input unset"
                    )
            for name in unit.get("required_environment_inputs") or []:
                if not filled.get(str(name)):
                    raise ValueError(
                        f"{name} is unset: supply the unit's declared request input or export it before installing"
                    )
            # OMN-26412: a command the unit's tick runs names an interpreter this host must hold; refuse the install
            # once, here, and not at every tick.
            for name in unit.get("executable_environment") or []:
                value = filled.get(str(name), "")
                if not read_command_executable(value):
                    raise ValueError(
                        f"{name} {value!r}: its first word is not an executable file on this host; "
                        "provision that interpreter or declare another before installing"
                    )
        return filled

    @staticmethod
    def probe_argv(unit: dict[str, Any]) -> list[str]:
        """The arguments the start check passes to the unit's module: the unit's declared ``probe_argv``.

        A module whose ``--help`` runs a real pass (the landing mains) declares a probe its main honours without a
        pass, a bus read or a write (OMN-23604). A unit declaring none is checked with the help request, as before.
        """
        if "probe_argv" not in unit:
            return list(DEFAULT_START_CHECK_ARGV)
        declared = unit["probe_argv"]
        if (
            not isinstance(declared, list)
            or not declared
            or not all(isinstance(word, str) and word for word in declared)
        ):
            raise ValueError(
                f"{unit['module']} declares a probe_argv that is not a non-empty list of non-empty words: {declared!r}"
            )
        return list(declared)

    def tick_arguments(
        self, request: ModelRegistryUnitsRequest, unit: dict[str, Any]
    ) -> list[str]:
        """The arguments the rendered unit passes to its module at every tick, so the start check runs the real argv."""
        root = Path(request.registry_root)
        evidence_dir = str((Path(request.home) / str(unit["evidence_file"])).parent)
        tick_root = str(root)
        if (
            unit.get("platform") != "systemd"
            and unit.get("tick_omni_home") != "registry_root"
            and unit.get("launchd_root")
        ):
            tick_root = str(Path(request.home) / str(unit["launchd_root"]))
        return ["--omni-home", tick_root, "--state-dir", evidence_dir]

    def start_check(
        self,
        request: ModelRegistryUnitsRequest,
        unit: dict[str, Any],
        uv: str,
        python: str,
        project: Path,
        canonical: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        """Run ``<module> <probe_argv>`` with the environment the rendered unit carries (OMN-23514 child).

        On the canonical clone, whose live ``.venv`` other processes import from, an existing environment is read as it
        stands (``--no-sync``): a sync here is an in-place, non-atomic write that races those readers (OMN-19998), and
        the clone's environment is changed only by its declared reconcile path. An absent environment is still built.

        The check is what the unit will do at its first tick, so the rendered environment, the request's path overrides
        included, is applied over the installing shell's: an overlay root that only the request names is then present.
        ``env`` carries the assignments so the injected runner keeps its one-argument shape.
        """
        rendered = [
            f"{name}={value}" for name, value in self.environment(request, unit).items()
        ]
        # OMN-28506: ``uv run`` syncs <project>/.venv in place, and a process importing mid-sync fails with
        # ModuleNotFoundError. A project with a lock runs from an environment built once for that lock, which ``.venv``
        # links to; the probe then runs against it without syncing.
        managed = environment_fingerprint(project, python) is not None
        if managed:
            built = ensure_environment(
                self.run,
                uv,
                python,
                project,
                programs=self.unit_programs(project),
                processes=lambda: process_texts(self.run, Path("/proc")),
                extras=load_environment_extras(),
            )
            if built.cause:
                return subprocess.CompletedProcess([uv, "sync"], 1, "", built.cause)
        live = canonical and (project / ".venv" / "bin" / "python").exists()

        def check(argv: list[str]) -> subprocess.CompletedProcess[str]:
            return self.run(
                [
                    "env",
                    *rendered,
                    uv,
                    "run",
                    "--frozen",
                    *(["--no-sync"] if managed or live else []),
                    "--python",
                    python,
                    "--project",
                    str(project),
                    "python",
                    "-m",
                    str(unit["module"]),
                    *self.tick_arguments(request, unit),
                    *argv,
                ]
            )

        probe = check(self.probe_argv(unit))
        pass_argv = unit.get("proof_pass_argv")
        if probe.returncode or not pass_argv:
            return probe
        # The unit's install proof is also one pass that must exit 0: a unit whose inputs do not exist on this host is not loaded.
        return check(list(pass_argv))

    def unit_programs(self, project: Path) -> list[str]:
        """The modules the units start that this project carries, with the workers a unit's own contract declares."""
        source = project / "src"
        found: set[str] = set()
        for unit in self.units.values():
            module = str(unit.get("module") or "")
            parts = module.split(".")
            if not module or not _carries(source, module):
                continue
            found.add(module)
            for end in range(len(parts), 1, -1):
                contract = source.joinpath(*parts[:end]) / "contract.yaml"
                if not contract.is_file():
                    continue
                document = yaml.safe_load(contract.read_text(encoding="utf-8")) or {}
                worker = document.get("worker") or {}
                declared = [
                    worker.get("module"),
                    *(e.get("module") for e in worker.get("also_serves") or []),
                ]
                found.update(
                    str(name)
                    for name in declared
                    if name and _carries(source, str(name))
                )
                break
        return sorted(found)

    def config_target(
        self, request: ModelRegistryUnitsRequest, unit: dict[str, Any]
    ) -> Path | None:
        """Where the unit's declared configuration file is written: the value of the environment variable the
        declaration names, which is the path the installed unit reads (a path override included)."""
        declared = unit.get("config_file")
        if not declared:
            return None
        name = str(declared["environment"])
        value = self.environment(request, unit).get(name)
        if not value:
            raise ValueError(
                f"{request.unit} declares a configuration file at ${name}, which the unit does not set"
            )
        return Path(value)

    def config_text(
        self, request: ModelRegistryUnitsRequest, unit: dict[str, Any]
    ) -> str:
        """The unit's declared configuration document with every placeholder filled.

        Built-in placeholders are {home} and {registry_root}. The others are the declaration's ``inputs``: each names a request field and an environment
        variable of the installing shell, and falls back to the value the unit's last install recorded, so a
        reinstall with no inputs reproduces the file. A placeholder nothing fills is refused, so a configuration is
        never written with a hole in it, except in a top-level key the declaration lists under ``optional_keys``:
        that key is left out of the document.
        """
        declared = unit.get("config_file")
        if not declared:
            return ""
        values = {
            "home": request.home,
            "registry_root": request.registry_root,
        }
        values.update(self.config_inputs(request, unit))

        def fill(node: Any) -> Any:
            return fill_placeholders(node, values, request.unit)

        document = dict(declared["document"])
        for key in declared.get("optional_keys") or []:
            if key in document:
                try:
                    fill(document[key])
                except ValueError:
                    del document[key]
        return json.dumps(fill(document), indent=1) + "\n"

    @staticmethod
    def branch_install(
        request: ModelRegistryUnitsRequest, canonical: bool
    ) -> dict[str, str] | None:
        """The branch-install entry of an install record: a non-canonical project with an expiry, else None."""
        if canonical or not request.branch_install_expires_at:
            return None
        return {"expires_at": request.branch_install_expires_at}

    def config_inputs(
        self, request: ModelRegistryUnitsRequest, unit: dict[str, Any]
    ) -> dict[str, str]:
        """The values of the configuration's declared inputs: the request, else the installing shell, else the last install."""
        declared = (unit.get("config_file") or {}).get("inputs") or {}
        if not declared:
            return {}
        root = Path(request.registry_root)
        record = root / str(unit["state_directory"]) / f"{request.unit}.installed.json"
        try:
            recorded = dict(
                json.loads(record.read_text(encoding="utf-8")).get("config_inputs")
                or {}
            )
        except (OSError, ValueError, AttributeError, TypeError):
            recorded = {}
        found: dict[str, str] = {}
        for name, source in declared.items():
            value = (
                str(getattr(request, str(source["field"]), "")).strip()
                or os.environ.get(str(source.get("env") or ""), "").strip()
                or str(recorded.get(str(name)) or "")
                or str(source.get("default") or "")
                .replace("{home}", request.home)
                .replace("{registry_root}", request.registry_root)
            )
            if value:
                found[str(name)] = value
        return found

    def declared_file_writes(
        self, request: ModelRegistryUnitsRequest, unit: dict[str, Any]
    ) -> list[tuple[Path, str, int]]:
        """The files a systemd unit declares under ``declared_files``: (path, text, mode) each, every placeholder filled.

        ``path`` and every string of ``document`` may use {home}, {registry_root} and {marketplace_root} (the request's; the
        last only when the request names one). A path that is not
        absolute after filling, or that is not under the request's home, is refused, and a placeholder nothing fills is
        refused naming it, so a declared file is never written with a hole in it or outside the home.
        """
        declared = unit.get("declared_files") or []
        if declared and unit.get("platform") != "systemd":
            raise ValueError(
                f"{unit['label']} declares declared_files; only systemd units may declare them"
            )
        values = {"home": request.home, "registry_root": request.registry_root}
        if request.marketplace_root:
            values["marketplace_root"] = request.marketplace_root
        home = Path(os.path.normpath(request.home))
        writes: list[tuple[Path, str, int]] = []
        for entry in declared:
            path = Path(
                os.path.normpath(
                    fill_placeholders(str(entry["path"]), values, request.unit)
                )
            )
            if not path.is_absolute() or home not in path.parents:
                raise ValueError(
                    f"{request.unit} declares the file {entry['path']!r}, which is not a path under the home {home}"
                )
            text = (
                json.dumps(
                    fill_placeholders(dict(entry["document"]), values, request.unit),
                    indent=1,
                )
                + "\n"
            )
            writes.append((path, text, int(str(entry.get("mode", "0600")), 8)))
        return writes

    @staticmethod
    def write_config(target: Path, text: str, mode: int) -> str:
        """Write ``text`` at ``target`` with ``mode`` and keep a differing file it replaces as ``<name>.previous``.

        Returns the path of the kept copy, or '' when nothing was replaced or the content was the same.
        """
        target.parent.mkdir(parents=True, exist_ok=True)
        kept = ""
        if target.is_file() and target.read_text(encoding="utf-8") != text:
            previous = target.with_name(target.name + ".previous")
            shutil.copyfile(target, previous)
            previous.chmod(mode)
            kept = str(previous)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=f".{target.name}.",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            handle.write(text)
        try:
            temporary.chmod(mode)
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
        return kept

    @staticmethod
    def timeout_args(unit: dict[str, Any]) -> str:
        """The wrapper's ProgramArguments entries for a unit that declares run_timeout_s, else nothing."""
        limit = unit.get("run_timeout_s")
        if limit is None:
            return ""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError(
                f"{unit['label']} declares run_timeout_s {limit!r}; it must be a whole number of seconds, at least 1"
            )
        return "".join(
            f"<string>{escape(part)}</string>\n    "
            for part in (TIMEOUT_INTERPRETER, "-e", TIMEOUT_PROGRAM, str(limit))
        )

    def render(
        self,
        request: ModelRegistryUnitsRequest,
        unit: dict[str, Any],
        project: Path,
        uv: str,
        python: str,
    ) -> str:
        if unit.get("environment_file"):
            raise ValueError(
                f"{unit['label']} declares environment_file {unit['environment_file']!r}; "
                "launchd units do not support an environment file, declare the variables instead"
            )
        if unit.get("kill_mode"):
            raise ValueError(
                f"{unit['label']} declares kill_mode {unit['kill_mode']!r}; "
                "launchd units do not support a kill mode, keep every process in the job's own care"
            )
        if "planned_restart_exit_status" in unit:
            raise ValueError(
                f"{unit['label']} declares planned_restart_exit_status {unit['planned_restart_exit_status']!r}; "
                "launchd units do not support planned_restart_exit_status, declare it on a systemd unit"
            )
        if unit.get("exec_condition_active_unit"):
            raise ValueError(
                f"{unit['label']} declares exec_condition_active_unit {unit['exec_condition_active_unit']!r}; "
                "launchd units do not support an exec condition, declare it on a systemd unit"
            )
        if unit.get("exec_condition_state_writer"):
            raise ValueError(
                f"{unit['label']} declares exec_condition_state_writer; "
                "launchd units do not support an exec condition, declare it on a systemd unit"
            )
        if unit.get("service_type"):
            raise ValueError(
                f"{unit['label']} declares service_type {unit['service_type']!r}; "
                "launchd units do not support a service type, launchd keeps a job alive with its own keys"
            )
        if unit.get("declared_files"):
            raise ValueError(
                f"{unit['label']} declares declared_files; only systemd units may declare them"
            )
        text = (NODE_DIR / str(unit["template"])).read_text(encoding="utf-8")
        process_type = str(unit.get("process_type") or DEFAULT_PROCESS_TYPE)
        if process_type not in PROCESS_TYPES:
            raise ValueError(
                f"{unit['label']} declares process_type {process_type!r}; launchd knows {sorted(PROCESS_TYPES)}"
            )
        timeout_args = self.timeout_args(unit)
        home, root = Path(request.home), Path(request.registry_root)
        job_root = (
            home / str(unit["launchd_root"]) if unit.get("launchd_root") else root
        )
        evidence = home / str(unit["evidence_file"])
        state = root / str(unit["state_directory"])
        environment = "".join(
            f"\n    <key>{escape(name)}</key><string>{escape(value)}</string>"
            for name, value in self.environment(request, unit).items()
        )
        user = self.run(["id", "-un"]).stdout.strip() or os.environ.get("USER", "")
        values = {
            "LABEL": str(unit["label"]),
            "UNIT": request.unit,
            "UV": uv,
            "PYTHON": python,
            "PROJECT": str(project),
            "MODULE": str(unit["module"]),
            # launchd holds no grant to an external volume: a job started with a working directory there waits in getcwd
            # forever, and one that writes there is refused. A unit may declare launchd_root, relative to the home, to stand
            # in for the registry root in the job (working directory, OMNI_HOME, the tick's --omni-home); undeclared, the
            # job keeps the registry root.
            "OMNI_HOME": str(job_root),
            # A unit whose tick reads the registry root itself (the lane closeout sweep reads its worktrees) declares
            # tick_omni_home: registry_root; the job still stands in job_root, only the tick's --omni-home is the real root.
            "TICK_OMNI_HOME": str(root)
            if unit.get("tick_omni_home") == "registry_root"
            else str(job_root),
            "EVIDENCE_DIR": str(evidence.parent),
            "HOME": str(home),
            "USER": user,
            "STATE_DIR": str(state),
            # launchd opens the log files before the job runs, so a state directory on an external volume (a registry
            # root that links to /Volumes) ends the job with EX_CONFIG and no log. A unit may declare log_directory,
            # relative to the home, to keep its logs off the registry root; undeclared, the logs sit in the state directory.
            "LOG_DIR": str(home / str(unit["log_directory"]))
            if unit.get("log_directory")
            else str(state),
            "START_INTERVAL": str(unit["schedule"]["start_interval"]),
            "PROCESS_TYPE": process_type,
        }
        for key, value in values.items():
            text = text.replace(f"__{key}__", escape(value))
        text = text.replace(
            "__RUN_AT_LOAD__",
            "<true/>" if unit["schedule"]["run_at_load"] else "<false/>",
        )
        text = text.replace("__ENVIRONMENT__", environment)
        text = text.replace("__TIMEOUT_ARGS__", timeout_args)
        text = text.replace(
            "__TICK_SYNC_ARGS__",
            "<string>--no-sync</string>" if unit.get("tick_no_sync") else "",
        )
        plistlib.loads(
            text.encode("utf-8")
        )  # a plist that does not parse is never written
        return text

    # ------------------------------------------------------------------ modes

    def dispatch(
        self, request: ModelRegistryUnitsRequest, unit: dict[str, Any]
    ) -> ModelRegistryUnitsResult:
        label = str(unit["label"])
        home, root = Path(request.home), Path(request.registry_root)
        state = root / str(unit["state_directory"])
        evidence = home / str(unit["evidence_file"])
        plist = home / "Library/LaunchAgents" / f"{label}.plist"
        record = state / f"{request.unit}.installed.json"
        domain = "gui/" + self.run(["id", "-u"]).stdout.strip()
        target = f"{domain}/{label}"

        if request.mode == "kickstart":
            done = self.run(["launchctl", "kickstart", target])
            return self.result(
                request,
                done.returncode,
                out=done.stdout + f"kickstarted {label} once\n",
                error=done.stderr,
            )
        if request.mode == "uninstall":
            stopped = self.run(["launchctl", "bootout", target])
            plist.unlink(missing_ok=True)
            ended = self.stop_running_tick(unit, request)
            return self.result(
                request,
                0,
                out=stopped.stdout
                + ended
                + f"removed {label} (state under {state} is left in place)\n",
            )
        if request.mode == "rollback":
            kept, manifest = read_previous(state, request.unit)
            self.run(["launchctl", "bootout", target])
            ended = self.stop_running_tick(unit, request)
            restored = restore_previous(kept, manifest)
            if plist.exists():
                started = self.run(["launchctl", "bootstrap", domain, str(plist)])
                if started.returncode:
                    return self.result(
                        request,
                        started.returncode,
                        out=started.stdout,
                        error=f"the previous {label} was put back and launchctl refused it:\n{started.stderr}",
                    )
            return self.result(
                request, 0, out=ended + f"rolled back {label}: {'; '.join(restored)}\n"
            )
        if request.mode == "status":
            return self.status(request, unit, target, evidence, state, record)

        project, canonical = self.project_for(request, unit)
        if canonical and not request.expected_revision:
            revision = self.head_of(project)
        else:
            revision = self.checkout_revision(project, unit, request.expected_revision)
        uv = shutil.which("uv")
        if uv is None:
            raise ValueError(f"uv is not on PATH; it runs {unit['module']} for {label}")
        python = self.interpreter_for(unit)
        text = self.render(request, unit, project, uv, python)
        config_path = self.config_target(request, unit)
        config = self.config_text(request, unit)
        if request.mode == "dry-run":
            return self.result(
                request,
                0,
                out=text
                + (f"\nconfiguration {config_path}:\n{config}" if config else ""),
                rendered=text,
                project=project,
                revision=revision,
                canonical=canonical,
                config=config,
                config_path=str(config_path or ""),
            )
        proof = self.start_check(request, unit, uv, python, project, canonical)
        if proof.returncode:
            raise ValueError(
                f"{unit['module']} does not start from {project} (start check: {' '.join([*self.tick_arguments(request, unit), *self.probe_argv(unit)])}); {label} was not loaded:\n{proof.stdout}{proof.stderr}"
            )
        state.mkdir(parents=True, exist_ok=True)
        if unit.get("launchd_root"):
            (home / str(unit["launchd_root"])).mkdir(parents=True, exist_ok=True)
        kept_config = ""
        if config_path is not None:
            kept_config = self.write_config(
                config_path,
                config,
                int(str(unit["config_file"].get("mode", "0600")), 8),
            )
        plist.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="registry-units-") as scratch:
            rendered = Path(scratch) / "agent.plist"
            rendered.write_text(text, encoding="utf-8")
            rendered.chmod(0o600)
            self.run(["launchctl", "bootout", target])
            ended = self.stop_running_tick(unit, request)
            if not plist.exists() or plist.read_text(encoding="utf-8") != text:
                keep_previous(state, request.unit, {"plist": plist, "record": record})
            shutil.move(str(rendered), str(plist))
        started = self.run(["launchctl", "bootstrap", domain, str(plist)])
        if started.returncode:
            return self.result(
                request,
                started.returncode,
                out=started.stdout,
                error=started.stderr,
                project=project,
                revision=revision,
                canonical=canonical,
            )
        record.write_text(
            json.dumps(
                {
                    "unit": request.unit,
                    "label": label,
                    "project": str(project),
                    "project_is_canonical": canonical,
                    "held": request.held,
                    "branch_install": self.branch_install(request, canonical),
                    "branch": request.branch,
                    "revision": revision,
                    "config_inputs": self.config_inputs(request, unit),
                    "installed_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                },
                indent=1,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        return self.result(
            request,
            0,
            out=f"installed {label}: {unit['schedule']['description']}, runs {unit['module']} from {project} at {revision}, "
            f"heartbeat {evidence}, logs in {state}\n"
            + ended
            + (
                f"wrote configuration {config_path}"
                + (
                    f", kept the file it replaced as {kept_config}"
                    if kept_config
                    else ""
                )
                + "\n"
                if config_path is not None
                else ""
            ),
            rendered=text,
            project=project,
            revision=revision,
            canonical=canonical,
            record=str(record),
            config=config,
            config_path=str(config_path or ""),
        )

    # ------------------------------------------------------------------ systemd

    @staticmethod
    def systemd_value(value: str) -> str:
        """A value placed inside a double-quoted systemd word; one systemd cannot hold unchanged is refused."""
        if any(c in value for c in '"\\\n'):
            raise ValueError(
                f"{value!r} holds a quote, backslash or newline a systemd unit cannot carry"
            )
        return value.replace("%", "%%")

    def environment_file(
        self, request: ModelRegistryUnitsRequest, unit: dict[str, Any]
    ) -> str:
        """The EnvironmentFile line of a systemd unit that declares one, else an empty line.

        The declaration is a path relative to the home, and the line carries a leading dash, so a host that has no
        such file still runs the unit. A path that is absolute, climbs out of the home, or holds a character an
        unquoted systemd word cannot carry is refused: the line is never quoted, so whitespace, a quote or a
        backslash in it would not be the path the contract declared.
        """
        declared = str(unit.get("environment_file") or "")
        if not declared:
            return ""
        relative = Path(declared)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError(
                f"{unit['label']} declares environment_file {declared!r}; it must be a path relative to the home"
            )
        path = f"{request.home}/{declared}"
        if any(character.isspace() or character in '"\\' for character in path):
            raise ValueError(
                f"{path!r} holds whitespace, a quote or a backslash a systemd EnvironmentFile cannot carry"
            )
        return f"EnvironmentFile=-{self.systemd_value(path)}"

    def store_reader(
        self, request: ModelRegistryUnitsRequest, unit: dict[str, Any]
    ) -> str:
        """The words that start the unit's program through the host store reader, else an empty string (OMN-27054).

        A unit declaring ``store_environment`` takes the names it asks for from store keys under the host prefix and
        starts its program only when every name answers; it carries no value and no environment file, so one that
        declares both is refused. The prefix is the request's ``host_name`` upper-cased, and an install naming none is
        refused rather than guessed.
        """
        store = unit.get("store_environment")
        if not store:
            return ""
        if unit.get("environment_file"):
            raise ValueError(
                f"{unit['label']} declares store_environment and an environment_file; the store names replace the file"
            )
        prefix = re.sub(r"[^A-Z0-9]+", "_", request.host_name.upper()).strip("_")
        if not prefix:
            raise ValueError(
                f"{unit['label']} reads its settings from store keys under the host prefix: the request names no host_name"
            )
        folder = str(store["folder"])
        if "{snapshot_store_folder}" in folder:
            if not request.snapshot_store_folder:
                raise ValueError(
                    f"{unit['label']} reads its key from a store folder the request must name: "
                    "set ONEX_LINEAR_SNAPSHOT_STORE_FOLDER or pass --snapshot-store-folder"
                )
            folder = folder.replace(
                "{snapshot_store_folder}", request.snapshot_store_folder
            )
        words = [
            str(store["interpreter"]),
            str(store["reader"]).replace("{registry_root}", request.registry_root),
            f"{request.home}/{store['identity_file']}",
            "--folder",
            folder,
            "--timeout-seconds",
            str(store["timeout_s"]),
            *(
                f"{name}={str(key).replace('{host_prefix}', prefix)}"
                for name, key in store["names"].items()
            ),
            "--",
        ]
        if any(
            not NAME.fullmatch(w.split("=")[0]) for w in words[7:-1]
        ) or PLACEHOLDER.search(" ".join(words)):
            raise ValueError(f"{unit['label']} store_environment names are malformed")
        return " ".join(f'"{self.systemd_value(w)}"' for w in words) + " "

    def kill_mode(self, unit: dict[str, Any]) -> str:
        """The KillMode line of a systemd unit that declares one, else nothing.

        A oneshot service that starts processes meant to outlive it (the drift owner's dispatch starts lane
        runners) declares ``process``: with systemd's default ``control-group`` the exit of the main process
        SIGTERMs every process left in the unit's cgroup. ``mixed`` is the other mode a unit may name; anything
        else is refused rather than written as a line systemd would reject or misread.
        """
        declared = str(unit.get("kill_mode") or "")
        if not declared:
            return ""
        if declared not in ("mixed", "process"):
            raise ValueError(
                f"{unit['label']} declares kill_mode {declared!r}; it must be one of: mixed, process"
            )
        return f"\nKillMode={declared}"

    @staticmethod
    def exec_condition(unit: dict[str, Any]) -> str:
        """The ExecCondition line of a systemd unit that declares ``exec_condition_active_unit``, else nothing.

        The service runs a pass only while that user unit is active, so a tick that reads another unit's output
        runs only on the host where that unit runs; a non-zero answer skips the pass without a failed mark
        (exit 1 to 254 is a skipped start, 255 and above a failure).
        """
        declared = unit.get("exec_condition_active_unit")
        if declared is None:
            return ""
        if not isinstance(declared, str) or not re.fullmatch(
            r"[A-Za-z0-9_.@:-]+\.service", declared
        ):
            raise ValueError(
                f"{unit['label']} declares exec_condition_active_unit {declared!r}; "
                "it must name a .service unit"
            )
        return f"\nExecCondition=/usr/bin/systemctl --user -q is-active {declared}"

    def state_writer_condition(
        self,
        request: ModelRegistryUnitsRequest,
        unit: dict[str, Any],
        root: Path,
        python: str,
    ) -> str:
        """The ExecCondition line of a unit that declares ``exec_condition_state_writer``, else nothing.

        The pass runs while the state file's ``last_tick`` is younger than ``max_age_s``; a missing,
        unreadable or stale state file exits 1, which systemd treats as a skipped start. Several hosts
        run the watcher serve unit and one of them writes the state, so only the host the request's
        ``watcher_serve_host`` names renders the unit: the install is refused anywhere else.
        """
        declared = unit.get("exec_condition_state_writer")
        if declared is None:
            return ""
        state_path = declared.get("state_path") if isinstance(declared, dict) else None
        max_age = declared.get("max_age_s") if isinstance(declared, dict) else None
        if (
            not isinstance(state_path, str)
            or not state_path
            or type(max_age) is not int
        ):
            raise ValueError(
                f"{unit['label']} declares exec_condition_state_writer {declared!r}; "
                "it must name a state_path and a whole max_age_s"
            )
        serve = request.watcher_serve_host.strip()
        host = (request.host_name or request.ledger_host_name).strip()
        if not serve or not host:
            raise ValueError(
                f"{unit['label']} declares exec_condition_state_writer: the install needs "
                "watcher_serve_host (--watcher-serve-host or ONEX_PR_WATCHER_SERVE_HOST) "
                "and host_name (--host-name or ledger_host_name)"
            )
        destination = serve.rsplit("@", 1)[-1]
        if destination != host:
            # The table is read only when the serve host's plain destination does not already
            # equal this install's host.
            try:
                table = self.hosts()
            except NodeOverlayError as exc:
                raise ValueError(f"the lab host table cannot be read: {exc}") from exc
            row = next((row for row in table.hosts if row.name == host), None)
            candidates = (
                (row.target, *row.fallback_targets, *row.hostnames)
                if row is not None
                else ()
            )
            if destination not in tuple(
                candidate.rsplit("@", 1)[-1] for candidate in candidates
            ):
                raise ValueError(
                    f"{unit['label']} runs only on the declared watcher serve host {serve}; "
                    f"this install is for {host}"
                )
        words = [
            python,
            "-c",
            STATE_WRITER_PROGRAM,
            str(root / state_path),
            str(max_age),
        ]
        quoted = " ".join(f'"{self.systemd_value(word)}"' for word in words)
        return f"\nExecCondition={quoted}"

    @staticmethod
    def cpu_quota(unit: dict[str, Any]) -> str:
        """The CPUQuota line of a systemd unit that declares ``cpu_quota_percent``, else nothing.

        The percent of one CPU the unit's whole cgroup may use (800 is eight cores); the value is the unit's own
        declared setting, never written by the renderer. A value that is not a positive integer is refused rather than
        written as a line systemd would reject.
        """
        declared = unit.get("cpu_quota_percent")
        if declared is None:
            return ""
        if isinstance(declared, bool) or not isinstance(declared, int) or declared < 1:
            raise ValueError(
                f"{unit['label']} declares cpu_quota_percent {declared!r}; it must be a positive integer"
            )
        return f"\nCPUQuota={declared}%"

    @staticmethod
    def planned_restart_exit_status(unit: dict[str, Any]) -> str:
        """The SuccessExitStatus/RestartForceExitStatus lines for a ``simple`` unit declaring ``planned_restart_exit_status``, else nothing.

        The declared exit code is a planned reload, not a failure: systemd treats it as success and restarts the unit.
        0 is success already and 1 is the ordinary crash code, so only a plain int in 2..255 is accepted.
        """
        declared = unit.get("planned_restart_exit_status")
        if declared is None:
            return ""
        if (
            isinstance(declared, bool)
            or not isinstance(declared, int)
            or not 2 <= declared <= 255
        ):
            raise ValueError(
                f"{unit['label']} declares planned_restart_exit_status {declared!r}; "
                "planned_restart_exit_status must be a plain integer between 2 and 255"
            )
        return f"\nSuccessExitStatus={declared}\nRestartForceExitStatus={declared}"

    @staticmethod
    def service_type(unit: dict[str, Any]) -> str:
        """The service type a systemd unit declares: ``oneshot`` (a timer-fired tick, the default) or ``simple``."""
        declared = str(unit.get("service_type") or "oneshot")
        if declared not in SERVICE_TYPES:
            raise ValueError(
                f"{unit['label']} declares service_type {declared!r}; it must be one of: {', '.join(SERVICE_TYPES)}"
            )
        return declared

    def service_type_lines(self, unit: dict[str, Any]) -> str:
        """The Type line of the service, and for a ``simple`` unit its restart policy.

        A long-running unit (the Temporal server and worker) is Type=simple, so it reads ``active (running)`` once it
        runs; Restart=on-failure starts it again after RestartSec, the start interval the node's other long-running
        units use between a timer start and the next. The timer stays: it starts the unit at load and after a clean exit.
        """
        declared = self.service_type(unit)
        if "planned_restart_exit_status" in unit and declared != "simple":
            raise ValueError(
                f"{unit['label']} declares planned_restart_exit_status {unit['planned_restart_exit_status']!r}; "
                "planned_restart_exit_status requires service_type simple"
            )
        if declared == "oneshot":
            return "Type=oneshot"
        delay = int(unit["schedule"]["start_interval"])
        return (
            "# A long-running service: Type=simple, started again on failure; the timer starts it at load.\n"
            f"Type=simple\nRestart=on-failure\nRestartSec={delay}"
            + self.planned_restart_exit_status(unit)
        )

    @staticmethod
    def calendar_expression(label: str, interval: int) -> str:
        """The OnCalendar slot grid of a start interval that divides a day, on the wall clock (OMN-26097).

        OnActiveSec measures from the moment the timer unit loads, so every daemon-reload moves the first run a full
        interval out and a host that reloads more often than the interval never runs the unit. A calendar slot does
        not move. An interval that does not divide a day has no stable slot grid and is refused.
        """
        if interval <= 0 or SECONDS_PER_DAY % interval != 0:
            raise ValueError(
                f"{label} start_interval {interval} does not divide a day ({SECONDS_PER_DAY} s): "
                "a run_at_load false timer is a calendar slot grid and needs an interval that divides a day"
            )
        if interval % 3600 == 0:
            return (
                f"*-*-* 00/{interval // 3600}:00:00"
                if interval < SECONDS_PER_DAY
                else "*-*-* 00:00:00"
            )
        if interval % 60 == 0 and 3600 % interval == 0:
            return f"*-*-* *:00/{interval // 60}:00"
        if interval < 60 and 60 % interval == 0:
            return f"*-*-* *:*:00/{interval}"
        raise ValueError(
            f"{label} start_interval {interval} divides a day but is not a whole step of an hour, a minute or a second: "
            "no calendar slot grid expresses it"
        )

    def calendar_lines(self, label: str, interval: int) -> str:
        return (
            f"OnCalendar={self.calendar_expression(label, interval)}\nPersistent=true"
        )

    def render_systemd(
        self,
        request: ModelRegistryUnitsRequest,
        unit: dict[str, Any],
        project: Path,
        uv: str,
        python: str,
    ) -> tuple[str, str]:
        """The service and the timer text of a systemd registry_module_tick unit."""
        home, root = Path(request.home), Path(request.registry_root)
        evidence = home / str(unit["evidence_file"])
        state = root / str(unit["state_directory"])
        interval = int(unit["schedule"]["start_interval"])
        environment = " ".join(
            f'"{self.systemd_value(name)}={self.systemd_value(value)}"'
            for name, value in self.environment(request, unit).items()
        )
        user = self.run(["id", "-un"]).stdout.strip() or os.environ.get("USER", "")
        values = {
            "LABEL": str(unit["label"]),
            "UNIT": request.unit,
            "UV": uv,
            "PYTHON": python,
            "PROJECT": str(project),
            "MODULE": str(unit["module"]),
            "OMNI_HOME": str(root),
            "EVIDENCE_DIR": str(evidence.parent),
            "HOME": str(home),
            "USER": user,
            "STATE_DIR": str(state),
            "RUN_TIMEOUT": str(int(unit["schedule"].get("run_timeout_s") or interval)),
            "START_INTERVAL": str(interval),
            "DESCRIPTION": str(unit["schedule"]["description"]),
        }
        service = (NODE_DIR / str(unit["template"])).read_text(encoding="utf-8")
        timer = (NODE_DIR / str(unit["timer_template"])).read_text(encoding="utf-8")
        for key, value in values.items():
            service = service.replace(f"__{key}__", self.systemd_value(value))
            timer = timer.replace(f"__{key}__", self.systemd_value(value))
        service = service.replace(
            "__ENVIRONMENT__", f"Environment={environment}" if environment else ""
        )
        service = service.replace(
            "__ENVIRONMENT_FILE__", self.environment_file(request, unit)
        )
        service = service.replace("__STORE_READER__", self.store_reader(request, unit))
        service = service.replace(
            "__KILL_MODE__",
            self.kill_mode(unit)
            + self.cpu_quota(unit)
            + self.exec_condition(unit)
            + self.state_writer_condition(request, unit, root, python),
        )
        service = service.replace("__SERVICE_TYPE__", self.service_type_lines(unit))
        service = service.replace(
            "__TICK_SYNC_ARGS__", '"--no-sync"' if unit.get("tick_no_sync") else ""
        )
        timer = timer.replace(
            "__RUN_AT_LOAD__",
            "OnActiveSec=1s"
            if unit["schedule"]["run_at_load"]
            else self.calendar_lines(str(unit["label"]), interval),
        )
        left = re.search(r"__[A-Z_]+__", service + timer)
        if (
            left is not None
        ):  # a template placeholder this renderer does not fill is never written
            raise ValueError(
                f"{unit['label']} template leaves {left.group(0)} unfilled"
            )
        return service, timer

    def restore_retired(
        self, request: ModelRegistryUnitsRequest, retired: str
    ) -> ModelRegistryUnitsResult:
        """Enable and start the unit an install retired; nothing to do when it retired none."""
        if not retired:
            return self.result(request, 0)
        done = self.run(["systemctl", "--user", "enable", "--now", f"{retired}.timer"])
        if done.returncode:
            return self.result(
                request,
                done.returncode,
                out=done.stdout,
                error=f"the retired {retired}.timer could not be enabled again:\n{done.stderr}",
            )
        return self.result(request, 0, out=f"enabled {retired}.timer again\n")

    def dispatch_systemd(
        self, request: ModelRegistryUnitsRequest, unit: dict[str, Any]
    ) -> ModelRegistryUnitsResult:
        label = str(unit["label"])
        home, root = Path(request.home), Path(request.registry_root)
        state = root / str(unit["state_directory"])
        evidence = home / str(unit["evidence_file"])
        unit_dir = home / ".config/systemd/user"
        service_path = unit_dir / f"{label}.service"
        timer_path = unit_dir / f"{label}.timer"
        record = state / f"{request.unit}.installed.json"
        systemctl = ["systemctl", "--user"]

        if request.mode == "kickstart":
            done = self.run([*systemctl, "start", "--no-block", f"{label}.service"])
            return self.result(
                request,
                done.returncode,
                out=done.stdout + f"started {label}.service once\n",
                error=done.stderr,
            )
        if request.mode == "uninstall":
            stopped = self.run([*systemctl, "disable", "--now", f"{label}.timer"])
            retired = retired_unit(record)
            service_path.unlink(missing_ok=True)
            timer_path.unlink(missing_ok=True)
            self.run([*systemctl, "daemon-reload"])
            # A unit that failed before its removal stays on `systemctl --user --failed` until its mark is reset;
            # a refusal is ignored, the removal has already happened (OMN-23961).
            self.run([*systemctl, "reset-failed", f"{label}.service", f"{label}.timer"])
            back = self.restore_retired(request, retired)
            if back.exit_code:
                return back
            return self.result(
                request,
                0,
                out=stopped.stdout
                + f"removed {label} (state under {state} is left in place)\n"
                + back.stdout,
            )
        if request.mode == "rollback":
            kept, manifest = read_previous(state, request.unit)
            self.run([*systemctl, "disable", "--now", f"{label}.timer"])
            retired = retired_unit(record)
            restored = restore_previous(kept, manifest)
            self.run([*systemctl, "daemon-reload"])
            if timer_path.exists():
                for verb in ("enable", "restart"):
                    started = self.run([*systemctl, verb, f"{label}.timer"])
                    if started.returncode:
                        return self.result(
                            request,
                            started.returncode,
                            out=started.stdout,
                            error=f"the previous {label} was put back and systemctl {verb} refused it:\n{started.stderr}",
                        )
            back = self.restore_retired(
                request, "" if retired_unit(record) == retired else retired
            )
            if back.exit_code:
                return back
            return self.result(
                request,
                0,
                out=f"rolled back {label}: {'; '.join(restored)}\n" + back.stdout,
            )
        if request.mode == "status":
            return self.status_systemd(request, unit, evidence, record)

        project, canonical = self.project_for(request, unit)
        if canonical and not request.expected_revision:
            revision = self.head_of(project)
        else:
            revision = self.checkout_revision(project, unit, request.expected_revision)
        uv = shutil.which("uv")
        if uv is None:
            raise ValueError(f"uv is not on PATH; it runs {unit['module']} for {label}")
        python = self.interpreter_for(unit)
        service, timer = self.render_systemd(request, unit, project, uv, python)
        text = service + "\n" + timer
        declared_files = self.declared_file_writes(request, unit)
        config_path = self.config_target(request, unit)
        config = self.config_text(request, unit)
        retired = retired_unit(record)
        if request.retire_unit:
            if request.retire_unit == label:
                raise ValueError(f"retire_unit names the unit being installed: {label}")
            if not (unit_dir / f"{request.retire_unit}.timer").exists():
                raise ValueError(
                    f"retire_unit: no {request.retire_unit}.timer under {unit_dir}; nothing was installed"
                )
        if request.mode == "dry-run":
            return self.result(
                request,
                0,
                out=text
                + (
                    f"\nwould disable {request.retire_unit}.timer\n"
                    if request.retire_unit
                    else ""
                )
                + "".join(
                    f"\ndeclared file {path}:\n{body}"
                    for path, body, _mode in declared_files
                )
                + (f"\nconfiguration {config_path}:\n{config}" if config else ""),
                rendered=text,
                project=project,
                revision=revision,
                canonical=canonical,
                config=config,
                config_path=str(config_path or ""),
            )
        proof = self.start_check(request, unit, uv, python, project, canonical)
        if proof.returncode:
            raise ValueError(
                f"{unit['module']} does not start from {project} (start check: {' '.join([*self.tick_arguments(request, unit), *self.probe_argv(unit)])}); {label} was not loaded:\n{proof.stdout}{proof.stderr}"
            )
        state.mkdir(parents=True, exist_ok=True)
        unit_dir.mkdir(parents=True, exist_ok=True)
        for path, body, mode in declared_files:
            self.write_config(path, body, mode)
        if config_path is not None:
            self.write_config(
                config_path,
                config,
                int(str(unit["config_file"].get("mode", "0600")), 8),
            )
        previous = {
            path: (path.read_bytes() if path.exists() else None)
            for path in (service_path, timer_path)
        }
        drop_ins = {
            f"drop_in_{name}": unit_dir / f"{label}.service.d" / name
            for name in unit.get("retired_drop_ins") or []
        }
        for path in drop_ins.values():
            if path.is_file():
                previous[path] = path.read_bytes()
        changed = (
            previous[service_path] != service.encode()
            or previous[timer_path] != timer.encode()
            or any(path.is_file() for path in drop_ins.values())
        )
        if changed:
            keep_previous(
                state,
                request.unit,
                {
                    "service": service_path,
                    "timer": timer_path,
                    "record": record,
                    **drop_ins,
                },
            )
        for path in drop_ins.values():
            path.unlink(missing_ok=True)
        for path, body in ((service_path, service), (timer_path, timer)):
            staged = path.with_name(f".{path.name}.staged")
            staged.write_text(body, encoding="utf-8")
            staged.chmod(0o644)
            staged.replace(path)
        steps = [[*systemctl, "daemon-reload"]]
        # A held unit whose timer is stopped stays stopped: its files are current, its timer is neither enabled nor started.
        held = (
            request.held
            and self.run([*systemctl, "is-active", f"{label}.timer"]).returncode != 0
        )
        if not held:
            steps += [
                [*systemctl, "enable", f"{label}.timer"],
                [*systemctl, "restart", f"{label}.timer"],
            ]
        # A changed unit file does not reach a process that already runs, and a timer start does not touch an active
        # service: a long-running unit is restarted here, when its text changed or it is not active.
        if (
            not held
            and self.service_type(unit) == "simple"
            and (
                changed
                or self.run([*systemctl, "is-active", f"{label}.service"]).returncode
            )
        ):
            steps.append([*systemctl, "restart", f"{label}.service"])
        for step in steps:
            done = self.run(step)
            if done.returncode:
                for (
                    path,
                    old,
                ) in (
                    previous.items()
                ):  # put the previous unit back, never leave a half install
                    if old is None:
                        path.unlink(missing_ok=True)
                    else:
                        path.write_bytes(old)
                self.run([*systemctl, "daemon-reload"])
                if previous[timer_path] is not None:
                    self.run([*systemctl, "restart", f"{label}.timer"])
                return self.result(
                    request,
                    done.returncode,
                    out=done.stdout,
                    error=f"{' '.join(step)} failed, previous unit restored:\n{done.stderr}",
                    project=project,
                    revision=revision,
                    canonical=canonical,
                )
        retired_line = ""
        if request.retire_unit:
            old_timer = f"{request.retire_unit}.timer"
            done = self.run([*systemctl, "disable", "--now", old_timer])
            if done.returncode:
                return self.result(
                    request,
                    done.returncode,
                    out=done.stdout,
                    error=f"{label} is installed but {old_timer} could not be disabled:\n{done.stderr}",
                    project=project,
                    revision=revision,
                    canonical=canonical,
                )
            retired = request.retire_unit
            retired_line = f"disabled {old_timer} (its files are kept; --uninstall or --rollback enables it again)\n"
        record.write_text(
            json.dumps(
                {
                    "unit": request.unit,
                    "retired_unit": retired,
                    "label": label,
                    "platform": "systemd",
                    "project": str(project),
                    "project_is_canonical": canonical,
                    "held": request.held,
                    "branch_install": self.branch_install(request, canonical),
                    "branch": request.branch,
                    "revision": revision,
                    "config_inputs": self.config_inputs(request, unit),
                    "installed_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                },
                indent=1,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        return self.result(
            request,
            0,
            out=f"installed {label}.timer: {unit['schedule']['description']}, runs {unit['module']} from {project} at "
            f"{revision}, heartbeat {evidence}, logs in {state}\n"
            + (f"{label}.timer is held: left stopped\n" if held else "")
            + retired_line,
            rendered=text,
            project=project,
            revision=revision,
            canonical=canonical,
            record=str(record),
            config=config,
            config_path=str(config_path or ""),
        )

    @staticmethod
    def missing_input_line(
        request: ModelRegistryUnitsRequest, unit: dict[str, Any]
    ) -> str:
        """The status line naming each required input the installed unit lacks; empty when it lacks none."""
        label = str(unit["label"])
        missing = missing_required_inputs(Path(request.home), unit, label)
        if not missing:
            return ""
        return (
            f"{label} MISSING INPUT: {', '.join(missing)} unset in the installed unit; its next run will refuse. "
            f"Install {request.unit} again with the input declared\n"
        )

    def status_systemd(
        self,
        request: ModelRegistryUnitsRequest,
        unit: dict[str, Any],
        evidence: Path,
        record: Path,
    ) -> ModelRegistryUnitsResult:
        label = str(unit["label"])
        out, failed = "", 0
        active = self.run(["systemctl", "--user", "is-active", f"{label}.timer"])
        if active.returncode == 0:
            out += f"LOADED {label}.timer\n"
        else:
            out += f"NOT LOADED {label}\n{label} NOT RUNNING: timer is {active.stdout.strip() or 'absent'}\n"
            failed = 1
        interval = int(unit["schedule"]["start_interval"])
        try:
            age = max(0.0, time.time() - evidence.stat().st_mtime)
            out += f"{evidence}: {int(age)} s old\n"
            if age > STALE_INTERVALS * interval:
                out += f"{label} NOT RUNNING: {evidence} is older than {STALE_INTERVALS * interval} s\n"
                failed = 1
        except OSError as exc:
            out += f"{label} NOT RUNNING: no readable {evidence} ({exc})\n"
            failed = 1
        try:
            recorded = json.loads(record.read_text(encoding="utf-8"))
            out += f"installed revision {recorded.get('revision')} of {recorded.get('project')}\n"
        except (OSError, ValueError):
            out += f"no install record at {record}\n"
        line = self.missing_input_line(request, unit)
        if line:
            out += line
            failed = 1
        text, differs = self.unit_text_lines(request, unit, record)
        out += text
        if differs:
            failed = 1
        return self.result(request, failed, out=out)

    def unit_text_lines(
        self, request: ModelRegistryUnitsRequest, unit: dict[str, Any], record: Path
    ) -> tuple[str, bool]:
        """Compare the installed service and timer files with the text the installer renders now.

        One line per file: IN SYNC, DIFFERS FROM RENDER (then every differing line) or NOT COMPARED with its reason.
        The project the render names is the request's override, else the one the install record names (a unit
        installed from a branch is judged against that branch), else the canonical clone.
        """
        label = str(unit["label"])
        unit_dir = Path(request.home) / ".config/systemd/user"
        project = self.project_for(request, unit)[0]
        if not request.project_path:
            try:
                recorded = json.loads(record.read_text(encoding="utf-8")).get("project")
            except (OSError, ValueError):
                recorded = None
            if recorded:
                project = Path(str(recorded))
        try:
            uv = shutil.which("uv")
            if uv is None:
                raise ValueError("uv is not on PATH")
            service, timer = self.render_systemd(
                request, unit, project, uv, self.interpreter_for(unit)
            )
        except (OSError, ValueError) as exc:
            return f"UNIT TEXT NOT COMPARED {label}: {exc}\n", False
        out, differs = "", False
        for suffix, rendered in ((".service", service), (".timer", timer)):
            path = unit_dir / f"{label}{suffix}"
            try:
                installed = path.read_text(encoding="utf-8")
            except OSError:
                out += f"UNIT TEXT NOT COMPARED {path}: unreadable\n"
                continue
            if installed == rendered:
                out += f"UNIT TEXT IN SYNC {path}\n"
                continue
            differs = True
            out += f"UNIT DIFFERS FROM RENDER {path}\n"
            for line in difflib.unified_diff(
                installed.splitlines(), rendered.splitlines(), lineterm="", n=0
            ):
                if line.startswith(("---", "+++", "@@")):
                    continue
                kind = "installed" if line.startswith("-") else "rendered"
                out += f"  {kind}: {line[1:]}\n"
        return out, differs

    def head_of(self, project: Path) -> str:
        head = self.run(["git", "-C", str(project), "rev-parse", "HEAD"])
        return head.stdout.strip() if head.returncode == 0 else ""

    def status(
        self,
        request: ModelRegistryUnitsRequest,
        unit: dict[str, Any],
        target: str,
        evidence: Path,
        state: Path,
        record: Path,
    ) -> ModelRegistryUnitsResult:
        label = str(unit["label"])
        out, failed = "", 0
        loaded = self.run(["launchctl", "print", target])
        if loaded.returncode == 0:
            out += f"LOADED {label}\n" + "".join(
                line + "\n"
                for line in loaded.stdout.splitlines()
                if re.match(r"^\s+(runs|last exit code|state) ", line)
            )
        else:
            out += f"NOT LOADED {label}\n{label} NOT RUNNING: agent is not loaded\n"
            failed = 1
        interval = int(unit["schedule"]["start_interval"])
        try:
            age = max(0.0, time.time() - evidence.stat().st_mtime)
            out += f"{evidence}: {int(age)} s old\n"
            if age > STALE_INTERVALS * interval:
                out += f"{label} NOT RUNNING: {evidence} is older than {STALE_INTERVALS * interval} s\n"
                failed = 1
        except OSError as exc:
            out += f"{label} NOT RUNNING: no readable {evidence} ({exc})\n"
            failed = 1
        try:
            recorded = json.loads(record.read_text(encoding="utf-8"))
            out += f"installed revision {recorded.get('revision')} of {recorded.get('project')}\n"
        except (OSError, ValueError):
            out += f"no install record at {record}\n"
        line = self.missing_input_line(request, unit)
        if line:
            out += line
            failed = 1
        return self.result(request, failed, out=out)

    @staticmethod
    def result(
        request: ModelRegistryUnitsRequest,
        code: int,
        *,
        out: str = "",
        error: str = "",
        rendered: str = "",
        project: Path | str = "",
        revision: str = "",
        canonical: bool = True,
        record: str = "",
        config: str = "",
        config_path: str = "",
    ) -> ModelRegistryUnitsResult:
        return ModelRegistryUnitsResult(
            unit=request.unit,
            mode=request.mode,
            status="failure" if code else "success",
            exit_code=code,
            stdout=out,
            stderr=error,
            rendered=rendered,
            project=str(project),
            revision=revision,
            project_is_canonical=canonical,
            record=record,
            config=config,
            config_path=config_path,
        )

    def copied_unit(
        self, request: ModelRegistryUnitsRequest, unit: dict[str, Any]
    ) -> ModelRegistryUnitsResult:
        """Stage and smoke a copied bundle before changing a loaded agent."""
        label = str(unit["label"])
        home = Path(request.home)
        install = home / str(unit["install_directory"])
        state = Path(request.registry_root) / str(unit["state_directory"])
        plist = home / "Library/LaunchAgents" / f"{label}.plist"
        rendered = ""
        digest = ""

        def result(
            code: int = 0, out: str = "", err: str = ""
        ) -> ModelRegistryUnitsResult:
            return ModelRegistryUnitsResult(
                unit=request.unit,
                mode=request.mode,
                status="failure" if code else "success",
                exit_code=code,
                stdout=out,
                stderr=err,
                rendered=rendered,
                project=request.source_root,
                bundle_sha256=digest,
                project_is_canonical=False,
            )

        def checked(argv: list[str]) -> subprocess.CompletedProcess[str]:
            done = self.run(argv)
            if done.returncode:
                raise ValueError(f"{argv[0]} exited {done.returncode}: {done.stderr}")
            return done

        try:
            domain = f"gui/{checked(['id', '-u']).stdout.strip()}"
            target = f"{domain}/{label}"
            if request.mode == "kickstart":
                checked(["launchctl", "kickstart", target])
                return result(out=f"kickstarted {label}\n")
            if request.mode == "uninstall":
                self.run(["launchctl", "bootout", target])
                plist.unlink(missing_ok=True)
                return result(
                    out=f"removed {label}; copied payload and state retained\n"
                )
            if request.mode == "rollback":
                kept, manifest = read_previous(state, request.unit)
                self.run(["launchctl", "bootout", target])
                restored = restore_previous(kept, manifest)
                if plist.exists():
                    checked(["launchctl", "bootstrap", domain, str(plist)])
                return result(out=f"rolled back {label}: {'; '.join(restored)}\n")
            if request.mode == "status":
                checked(["launchctl", "print", target])
                log = state / "runs.jsonl"
                rows = log.read_text(encoding="utf-8").splitlines()
                if not rows or time.time() - log.stat().st_mtime > 1800:
                    raise ValueError("runs.jsonl is empty or older than 30 minutes")
                return result(out=f"LOADED {label}\n{rows[-1]}\n")
            overlay_path = Path(__file__).resolve().parents[1] / self.relative(
                str(unit["payload_overlay"])
            )
            payload = ModelCopiedUnitPayload.model_validate(
                yaml.safe_load(overlay_path.read_text(encoding="utf-8"))
            )
            source = Path(request.source_root)
            if not request.source_root or not source.is_absolute():
                raise ValueError(
                    "source_root must name the absolute plugin root, with skills and src"
                )
            python = next(
                (
                    str(p)
                    for p in unit["interpreter_candidates"]
                    if os.access(p, os.X_OK)
                ),
                "",
            )
            if not python:
                raise ValueError("no declared executable interpreter exists")
            with tempfile.TemporaryDirectory(prefix="copied-unit-") as scratch:
                staged = Path(scratch) / "payload"
                staged.mkdir()
                for name in payload.copied_files:
                    relative = self.relative(str(name))
                    origin = source / relative
                    destination = staged / relative
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(origin, destination)
                for name in payload.copied_trees:
                    relative = self.relative(str(name))
                    shutil.copytree(
                        source / relative,
                        staged / relative,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".git"),
                    )
                script = self.relative(str(unit["script"]))
                # The same layout is tested here and installed below. Clean PYTHONPATH
                # in the command adapter; never point it at another checkout.
                checked([python, "-B", str(staged / script), "--help"])
                sha = hashlib.sha256()
                for path in sorted(p for p in staged.rglob("*") if p.is_file()):
                    sha.update(path.relative_to(staged).as_posix().encode() + b"\0")
                    sha.update(hashlib.sha256(path.read_bytes()).digest())
                digest = sha.hexdigest()
                schedule = unit["schedule"]
                # OMN-28309: only a payload whose arguments name {ledger} is handed the file.
                ledger_environment: dict[str, str] = {}
                ledger = ""
                if any("{ledger}" in str(arg) for arg in payload.arguments):
                    ledger = request.ledger_path or str(
                        Path(request.registry_root)
                        / "docs/tracking/ROLLING_WORK_LEDGER.md"
                    )
                    ledger_environment = {"ONEX_LEDGER_PATH": ledger}
                arguments = [
                    str(arg).format(state=str(state), ledger=ledger)
                    for arg in payload.arguments
                ]
                user = checked(["id", "-un"]).stdout.strip()
                rendered = plistlib.dumps(
                    {
                        "Label": label,
                        "ProgramArguments": [
                            python,
                            "-B",
                            str(install / script),
                            *arguments,
                        ],
                        "WorkingDirectory": request.registry_root,
                        "ProcessType": unit.get("process_type") or DEFAULT_PROCESS_TYPE,
                        "StartInterval": schedule["start_interval"],
                        "RunAtLoad": schedule["run_at_load"],
                        "EnvironmentVariables": {
                            "HOME": str(home),
                            "OMNI_HOME": request.registry_root,
                            "USER": user,
                            "LOGNAME": user,
                            **ledger_environment,
                            "ONEX_STATE_DIR": str(
                                Path(request.registry_root) / ".onex_state"
                            ),
                            "PATH": f"{home}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
                        },
                        "StandardOutPath": str(state / f"{request.unit}.out.log"),
                        "StandardErrorPath": str(state / f"{request.unit}.err.log"),
                    },
                    sort_keys=False,
                ).decode()
                candidate = Path(scratch) / "agent.plist"
                candidate.write_text(rendered, encoding="utf-8")
                checked(["plutil", "-lint", str(candidate)])
                if request.mode == "dry-run":
                    return result(out=rendered)
                if (
                    not plist.exists()
                    or plist.read_text(encoding="utf-8") != rendered
                    or self.installed_digest(state) != digest
                ):
                    keep_previous(
                        state,
                        request.unit,
                        {
                            "plist": plist,
                            "payload": install,
                            "install.json": state / "install.json",
                        },
                    )
                self.activate(
                    staged, install, candidate, plist, state, domain, target, checked
                )
                (state / "install.json").write_text(
                    json.dumps(
                        {"source_root": request.source_root, "bundle_sha256": digest}
                    )
                    + "\n",
                    encoding="utf-8",
                )
                return result(out=f"installed {label}; bundle_sha256={digest}\n")
        except (OSError, ValueError, shutil.Error) as exc:
            return result(1, err=f"{exc}\n")

    @staticmethod
    def installed_digest(state: Path) -> str:
        """The bundle digest the last install of a copied unit recorded, or empty when it recorded none."""
        record = state / "install.json"
        if not record.is_file():
            return ""
        try:
            return str(
                json.loads(record.read_text(encoding="utf-8")).get("bundle_sha256", "")
            )
        except ValueError:
            return ""

    @staticmethod
    def relative(name: str) -> Path:
        path = Path(name)
        if path.is_absolute() or ".." in path.parts or not path.parts:
            raise ValueError(f"payload path must stay relative: {name}")
        return path

    def activate(
        self,
        staged: Path,
        install: Path,
        candidate: Path,
        plist: Path,
        state: Path,
        domain: str,
        target: str,
        checked: Runner,
    ) -> None:
        """Keep the old payload and plist for rollback if bootstrap refuses."""
        install.parent.mkdir(parents=True, exist_ok=True)
        plist.parent.mkdir(parents=True, exist_ok=True)
        state.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix=".copied-unit-", dir=install.parent
        ) as scratch:
            swap = Path(scratch)
            ready = swap / "ready"
            shutil.copytree(staged, ready)
            previous = swap / "previous"
            old_plist = plist.read_bytes() if plist.exists() else None
            loaded = self.run(["launchctl", "print", target]).returncode == 0
            if loaded:
                checked(["launchctl", "bootout", target])
            replaced = False
            try:
                if install.exists():
                    install.rename(previous)
                ready.rename(install)
                replaced = True
                shutil.copy2(candidate, plist)
                checked(["launchctl", "bootstrap", domain, str(plist)])
            except (OSError, ValueError):
                if replaced:
                    shutil.rmtree(install)
                if previous.exists():
                    previous.rename(install)
                if old_plist is None:
                    plist.unlink(missing_ok=True)
                else:
                    plist.write_bytes(old_plist)
                    if loaded:
                        checked(["launchctl", "bootstrap", domain, str(plist)])
                raise

    @staticmethod
    def node_contract(node: str) -> Mapping[str, Any]:
        """The parsed contract.yaml of ``omnimarket.nodes.<node>``."""
        source = resources.files(f"omnimarket.nodes.{node}").joinpath("contract.yaml")
        return yaml.safe_load(source.read_text(encoding="utf-8")) or {}

    def undeclared_blank_settings(
        self, read_contract: Callable[[str], Mapping[str, Any]] | None = None
    ) -> list[tuple[str, str, str]]:
        """Sorted (variable, workflow, unit) for each setting a unit serves a workflow without.

        A unit serves the node of its ``module`` and, with ``serves_workers_of``, that contract's worker entries. A
        setting with no default needs the unit to declare it unless the contract says ``runs_while_blank``. A unit
        declares it in ``environment``, ``required_environment_inputs``, or ``host_file_inputs`` of its environment file.
        """
        read = read_contract or self.node_contract
        found: set[tuple[str, str, str]] = set()
        for unit, spec in self.units.items():
            served: list[tuple[str, str]] = []
            module = str(spec.get("module") or "")
            if module.startswith("omnimarket.nodes."):
                served.append((module.split(".")[2], module))
            if spec.get("serves_workers_of"):
                owner = str(spec["serves_workers_of"]).split(".")[2]
                worker = read(owner)["worker"]
                served.append((worker["module"].split(".")[2], worker["module"]))
                served += [(e["name"], e["module"]) for e in worker["also_serves"]]
            declared = set(spec.get("environment") or {})
            declared |= set(spec.get("required_environment_inputs") or [])
            if spec.get("environment_file"):
                declared |= set(spec.get("host_file_inputs") or [])
            for workflow, served_module in served:
                settings = read(served_module.split(".")[2]).get("env_dependencies")
                entries = (
                    settings.items()
                    if isinstance(settings, Mapping)
                    else [(e["name"], e) for e in settings or []]
                )
                for name, entry in entries:
                    if str(entry.get("default") or "").strip():
                        continue
                    if entry.get("runs_while_blank") is True or name in declared:
                        continue
                    found.add((name, workflow, unit))
        return sorted(found)
