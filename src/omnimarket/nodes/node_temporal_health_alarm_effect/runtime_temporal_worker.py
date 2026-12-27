# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Temporal worker of a lab host, run by its registry_module_tick unit (temporal-worker-systemd).

One persistent unit serves every task queue the ``worker`` block of this node's contract declares: workflow 1 (the
primary, ``worker.module``) and each ``worker.also_serves`` entry (the reader, the closer and the prune workflow). Each is
started as a child, ``python -m <module> <args>`` run with the interpreter at the real path of the environment of the
checkout the unit names in ``$<worker.project_environment>`` (``<checkout>/.venv``, resolved once at start, never
``uv run``), after building and switching to the environment of the present lock (the former one is kept when that
build fails), so a switch of ``.venv`` while the worker runs changes nothing for its children; against the address in the contract
(``ONEX_TEMPORAL_ADDRESS`` and ``ONEX_TEMPORAL_NAMESPACE`` override it). When any child ends, the others are ended and
this process exits non-zero, so the unit's ``Restart=on-failure`` starts every queue again; a worker that cannot reach the
server ends the same way. One exit is not a failure of the unit: a child that ends with ``EXIT_UNCONFIGURED`` (78, its
setting is not declared on this host) is named on one ``unconfigured`` line and tried again every
``worker.unconfigured_retry_s`` while the other queues keep their workers, so a module nobody configured never takes the
rest down. ``--queues a,b`` serves only those declared task queues and names the left-out ones
on the start line, so a worker can move to another runtime one queue at a time; a queue the contract does not declare is
refused with ``UnknownQueueError`` (exit 64) before any child starts. With none given every declared queue is served. A declared worker whose module the checkout does not carry (the
primary included: dev does not carry workflow 1) is left out and named in the start line; a checkout carrying none is
refused. ``--probe`` checks that the checkout carries a declared module and names what would be served, without a
connection.

A child that stays unconfigured for longer than ``worker.unconfigured_alarm_after_s`` raises one alarm row
(``HandlerTemporalUnconfiguredWorker``), and one recovery row once a child has stayed up for
``worker.unconfigured_served_after_s``. The age is read at each exit 78, so the row lands within one retry of the bound.

A child holds the code of the minute it started. The revision of the checkout is recorded at start and read again every
``worker.revision_poll_s``; when it has moved in a file a served worker module imports
(``HandlerTemporalWorkerRevision``), the children are ended and this process exits ``EXIT_REVISION_ADVANCED``, so the
restart policy starts them on the new code. A running activity is not waited for.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from omnimarket.handlers.process_environment import process_environment
from omnimarket.nodes.node_temporal_health_alarm_effect.handlers.handler_temporal_unconfigured_worker import (
    HandlerTemporalUnconfiguredWorker,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.handlers.handler_temporal_worker_revision import (
    HandlerTemporalWorkerRevision,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.models.model_temporal_unconfigured_worker import (
    ModelTemporalUnconfiguredWorkerRequest,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.models.model_temporal_worker_revision import (
    ModelTemporalWorkerRevisionRequest,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.runtime_temporal_health_alarm import (
    ledger_appender,
    load_settings,
)

CONTRACT = Path(__file__).with_name("contract.yaml")
EXIT_UNKNOWN_QUEUE = 64
"""The exit when a requested queue is not declared (sysexits EX_USAGE); no child has started."""
EXIT_UNCONFIGURED = 78
"""A worker's exit when its setting is not declared on this host (sysexits EX_CONFIG, as the lab fill tick uses it)."""
EXIT_REVISION_ADVANCED = 75
"""The exit when the served code moved, so the restart policy loads it (sysexits EX_TEMPFAIL)."""


class UnknownQueueError(ValueError):
    """A requested task queue the contract's worker block does not declare."""

    def __init__(self, unknown: list[str], declared: list[str]) -> None:
        self.unknown = unknown
        self.declared = declared
        super().__init__(
            f"task queue(s) {', '.join(unknown)} are not declared; declared: {', '.join(declared)}"
        )


def declared_queues(settings: dict[str, Any]) -> dict[str, str]:
    """Each declared task queue and the module that serves it (the primary first)."""
    queues: dict[str, str] = {}
    primary = str(settings.get("task_queue", "")).strip()
    if primary:
        queues[primary] = str(settings["module"])
    for entry in settings.get("also_serves") or []:
        queues[str(entry["task_queue"])] = str(entry["module"])
    return queues


def parse_queues(raw: str) -> list[str]:
    return [name.strip() for name in raw.split(",") if name.strip()]


def select_queues(settings: dict[str, Any], requested: list[str]) -> list[str]:
    """The requested queues in declared order; a queue the contract does not declare is refused."""
    declared = list(declared_queues(settings))
    unknown = [name for name in requested if name not in declared]
    if unknown:
        raise UnknownQueueError(unknown, declared)
    return [name for name in declared if name in requested]


def worker_settings() -> dict[str, Any]:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    settings = dict(document.get("worker") or {})
    for key in (
        "module",
        "project_environment",
        "address",
        "namespace",
        "unconfigured_retry_s",
        "unconfigured_alarm_after_s",
        "unconfigured_served_after_s",
        "revision_poll_s",
        "revision_git_timeout_s",
        "environment_build_timeout_s",
    ):
        if not str(settings.get(key, "")).strip():
            raise ValueError(f"the worker block of {CONTRACT.name} lacks {key}")
    if os.environ.get("ONEX_TEMPORAL_ADDRESS"):
        settings["address"] = os.environ["ONEX_TEMPORAL_ADDRESS"]
    if os.environ.get("ONEX_TEMPORAL_NAMESPACE"):
        settings["namespace"] = os.environ["ONEX_TEMPORAL_NAMESPACE"]
    return settings


def worker_project(settings: dict[str, Any]) -> Path:
    """The checkout the unit names, which must carry the worker module's package."""
    name = str(settings["project_environment"])
    raw = os.environ.get(name, "").strip()
    if not raw:
        raise ValueError(f"${name} names no checkout for the worker")
    project = Path(raw)
    modules = [str(settings["module"])] + [
        str(entry["module"]) for entry in settings.get("also_serves") or []
    ]
    if not (project / "pyproject.toml").is_file() or not any(
        module_present(project, module) for module in modules
    ):
        raise ValueError(
            f"${name}={project} is not a checkout carrying any declared worker module "
            f"({', '.join(modules)})"
        )
    return project


def module_present(project: Path, module: str) -> bool:
    """Whether the checkout carries ``module``: a package directory, or a module file."""
    path = project / "src" / Path(*module.split("."))
    return path.is_dir() or path.with_suffix(".py").is_file()


def environment_root(project: Path) -> Path:
    """The real folder of the checkout's environment; refused when it holds no interpreter."""
    root = (project / ".venv").resolve()
    if not (root / "bin" / "python").exists():
        raise ValueError(f"{project} has no environment: {root}/bin/python is missing")
    return root


BUILDER = "omnimarket.nodes.node_host_installer_registry_units.runtime_environment_before_start"


def environment_before_start(project: Path, timeout_s: float) -> None:
    """Build and switch to the environment of the present lock; on any failure the former one stays and is named.

    The builder runs as its own process, so this node imports nothing of the installer's. A project with no lock has
    nothing to build.
    """
    if not (project / "uv.lock").is_file():
        return
    command = [
        sys.executable,
        "-m",
        BUILDER,
        "--project",
        str(project),
        "--python",
        str(getattr(sys, "_base_executable", sys.executable)),
    ]
    try:
        done = subprocess.run(
            command, capture_output=True, text=True, check=False, timeout=timeout_s
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        _say({"environment_kept": f"{type(error).__name__}: {error}"})
        return
    if done.returncode:
        _say({"environment_kept": (done.stdout + done.stderr).strip()[-3000:]})


def child_environment(environment: Path, environ: dict[str, str]) -> dict[str, str]:
    """The children's environment: the pinned environment's programs first on PATH, as ``uv run`` put them."""
    path = str(environment / "bin")
    if environ.get("PATH"):
        path = f"{path}{os.pathsep}{environ['PATH']}"
    return {**environ, "PATH": path, "VIRTUAL_ENV": str(environment)}


def worker_argv(
    environment: Path, module: str, args: list[str], values: dict[str, str]
) -> list[str]:
    return [
        str(environment / "bin" / "python"),
        "-m",
        module,
        *[str(arg).format(**values) for arg in args],
    ]


def worker_commands(
    settings: dict[str, Any],
    project: Path,
    environment: Path,
    registry_root: str,
    queues: list[str] | None = None,
) -> tuple[list[list[str]], list[str]]:
    """One command per worker the checkout carries (the primary first), and the modules it lacks.

    ``queues`` limits the workers to those task queues; ``None`` serves every declared one.
    """
    by_module = {module: queue for queue, module in declared_queues(settings).items()}

    def wanted(module: str) -> bool:
        return queues is None or by_module.get(module) in queues

    values = {
        "address": str(settings["address"]),
        "namespace": str(settings["namespace"]),
        "registry_root": registry_root,
    }
    primary_args = [
        "worker",
        "--target-host",
        "{address}",
        "--namespace",
        "{namespace}",
    ]
    commands: list[list[str]] = []
    skipped: list[str] = []
    if not wanted(str(settings["module"])):
        pass
    elif module_present(project, str(settings["module"])):
        commands.append(
            worker_argv(environment, str(settings["module"]), primary_args, values)
        )
    else:
        skipped.append(str(settings["module"]))
    for entry in settings.get("also_serves") or []:
        module = str(entry["module"])
        if not wanted(module):
            continue
        if module_present(project, module):
            commands.append(
                worker_argv(environment, module, list(entry.get("args") or []), values)
            )
        else:
            skipped.append(module)
    return commands, skipped


def _end(children: list[subprocess.Popen[bytes]], grace: float) -> None:
    for child in children:
        if child.poll() is None:
            child.terminate()
    deadline = time.monotonic() + grace
    for child in children:
        try:
            child.wait(timeout=max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def _module_of(command: list[str]) -> str:
    """The module a child runs, for the line that names it."""
    return command[command.index("-m") + 1] if "-m" in command else command[0]


Reporter = Callable[[str, bool], bool]
"""Takes a child's module and whether it is served; false asks to be told again (a row was not appended)."""


def _report(report: Reporter | None, module: str, serving: bool) -> bool:
    """Tell the alarm; a failure of the alarm is named and never ends the unit."""
    if report is None:
        return True
    try:
        return report(module, serving)
    except Exception as error:  # the alarm informs; the queues keep their workers
        sys.stdout.write(
            json.dumps({"alarm_error": type(error).__name__, "module": module}) + "\n"
        )
        sys.stdout.flush()
        return False


def _say(line: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(line) + "\n")
    sys.stdout.flush()


@dataclass(frozen=True)
class RevisionWatch:
    """The start record of the served checkout and how often to read it again."""

    handler: HandlerTemporalWorkerRevision
    request: ModelTemporalWorkerRevisionRequest
    poll_s: float

    @property
    def loaded_files(self) -> frozenset[str]:
        return self.request.loaded_files

    def changed(self) -> list[str]:
        """The imported files that moved since the start; an unreadable checkout names none."""
        if not self.request.loaded_revision:
            return []
        result = self.handler.handle(self.request)
        if result.error:
            _say({"revision_unread": result.error})
        return list(result.changed_files)


def revision_watch(
    handler: HandlerTemporalWorkerRevision,
    project: Path,
    modules: Sequence[str],
    *,
    poll_s: float,
    git_timeout_s: float,
) -> RevisionWatch:
    """Record the revision the checkout serves and the files the modules import, before a child starts."""
    request = ModelTemporalWorkerRevisionRequest(
        project=project, modules=tuple(modules), git_timeout_s=git_timeout_s
    )
    start = handler.handle(request)
    if start.error:
        _say({"revision_unread": start.error})
    else:
        _say({"revision": start.revision, "watched_files": len(start.loaded_files)})
    return RevisionWatch(
        handler,
        request.model_copy(
            update={
                "loaded_revision": start.revision,
                # A move of the lock alone imports no changed file; the restart is what builds its environment.
                "loaded_files": start.loaded_files | {"uv.lock", "pyproject.toml"},
            }
        ),
        poll_s,
    )


def supervise(
    commands: list[list[str]],
    environ: dict[str, str],
    *,
    unconfigured_retry_s: float = 600.0,
    poll_interval: float = 1.0,
    grace: float = 15.0,
    served_after_s: float = 120.0,
    report: Reporter | None = None,
    watch: RevisionWatch | None = None,
) -> int:
    """Run every command as a child until any one ends; end the rest and return that one's code (never 0).

    A worker is never meant to end, so a clean exit is a failure too: ``Restart=on-failure`` then starts the unit again.
    A child that ends with ``EXIT_UNCONFIGURED`` is named, left out and started again after ``unconfigured_retry_s``; the
    others keep running. With no child left running the unit ends with that code. A SIGTERM (the unit's stop) ends every
    child and returns 0. With a ``watch``, a served file that moved ends every child and returns
    ``EXIT_REVISION_ADVANCED``.
    """
    running = {
        index: subprocess.Popen(command, env=environ)
        for index, command in enumerate(commands)
    }
    retry_at: dict[int, float] = {}
    served_due = {index: time.monotonic() + served_after_s for index in running}
    stopped: list[bool] = []
    read_due = time.monotonic() + (watch.poll_s if watch else 0.0)

    def on_term(_signum: int, _frame: object) -> None:
        stopped.append(True)

    previous = signal.signal(signal.SIGTERM, on_term)
    try:
        while not stopped:
            for index, child in list(running.items()):
                code = child.poll()
                if code is None:
                    continue
                if code != EXIT_UNCONFIGURED:
                    return code or 1
                del running[index]
                served_due.pop(index, None)
                retry_at[index] = time.monotonic() + unconfigured_retry_s
                sys.stdout.write(
                    json.dumps(
                        {
                            "unconfigured": _module_of(commands[index]),
                            "exit_code": code,
                            "retry_in_s": unconfigured_retry_s,
                        }
                    )
                    + "\n"
                )
                sys.stdout.flush()
                _report(report, _module_of(commands[index]), False)
            for index, due in list(served_due.items()):
                if time.monotonic() < due or running[index].poll() is not None:
                    continue
                if _report(report, _module_of(commands[index]), True):
                    del served_due[index]
                else:
                    served_due[index] = time.monotonic() + unconfigured_retry_s
            if not running:
                return EXIT_UNCONFIGURED
            if watch is not None and time.monotonic() >= read_due:
                changed = watch.changed()
                if changed:
                    _say({"revision_advanced": True, "changed": changed})
                    return EXIT_REVISION_ADVANCED
                read_due = time.monotonic() + watch.poll_s
            for index, due in list(retry_at.items()):
                if time.monotonic() >= due:
                    del retry_at[index]
                    running[index] = subprocess.Popen(commands[index], env=environ)
                    served_due[index] = time.monotonic() + served_after_s
            time.sleep(poll_interval)
        return 0
    finally:
        signal.signal(signal.SIGTERM, previous)
        _end(list(running.values()), grace)


def unconfigured_reporter(
    settings: dict[str, Any], environ: dict[str, str], state_dir: Path
) -> Reporter:
    """The alarm over the node's ledger appender, with the row cells of the node's ``config`` block."""
    config = load_settings(environ)
    handler = HandlerTemporalUnconfiguredWorker(
        alarm_after_s=float(settings["unconfigured_alarm_after_s"]),
        row_lane=config.row_lane,
        row_actor=config.row_actor,
        row_ticket=config.row_ticket,
        owner=config.alarm_owner,
        append=ledger_appender(
            environ, config.row_lane, orchestrator_lane=config.orchestrator_lane
        ),
    )
    host = environ.get("ONEX_HOST_NAME", "") or socket.gethostname()

    def report(module: str, serving: bool) -> bool:
        result = handler.handle(
            ModelTemporalUnconfiguredWorkerRequest(
                module=module,
                serving=serving,
                read_at=datetime.now(UTC),
                host=host,
                state_dir=state_dir,
            )
        )
        if result.row_kind != "none":
            sys.stdout.write(result.model_dump_json() + "\n")
            sys.stdout.flush()
        return result.outcome != "unappended"

    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="runtime_temporal_worker")
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--omni-home", dest="registry_root", default="")
    parser.add_argument("--state-dir", default="")
    parser.add_argument(
        "--queues",
        default=None,
        help="comma-separated task queues to serve (default: every declared queue)",
    )
    args = parser.parse_args(argv)
    settings = worker_settings()
    requested = parse_queues(args.queues or "")
    selected: list[str] | None = None
    if requested:
        try:
            selected = select_queues(settings, requested)
        except UnknownQueueError as error:
            sys.stdout.write(
                json.dumps(
                    {
                        "error": "UnknownQueueError",
                        "unknown": error.unknown,
                        "declared": error.declared,
                    }
                )
                + "\n"
            )
            return EXIT_UNKNOWN_QUEUE
    project = worker_project(settings)
    if args.probe:
        environment = (project / ".venv").resolve()
    else:
        environment_before_start(
            project, float(settings["environment_build_timeout_s"])
        )
        environment = environment_root(project)
    commands, skipped = worker_commands(
        settings, project, environment, args.registry_root, selected
    )
    served = [command[command.index("-m") + 1] for command in commands]
    subset: dict[str, Any] = {}
    if selected is not None:
        declared = list(declared_queues(settings))
        subset = {
            "served": selected,
            "left_out": [name for name in declared if name not in selected],
        }
    if args.probe:
        sys.stdout.write(
            json.dumps(
                {
                    "probe": "ok",
                    "project": str(project),
                    "serves": served,
                    "skipped": skipped,
                    **subset,
                }
            )
            + "\n"
        )
        return 0
    environ = child_environment(environment, dict(process_environment()))
    sys.stdout.write(
        json.dumps({"start": commands, "skipped": skipped, **subset}) + "\n"
    )
    sys.stdout.flush()
    revisions = HandlerTemporalWorkerRevision()
    watch = revision_watch(
        revisions,
        project,
        served,
        poll_s=float(settings["revision_poll_s"]),
        git_timeout_s=float(settings["revision_git_timeout_s"]),
    )
    return supervise(
        commands,
        environ,
        watch=watch,
        unconfigured_retry_s=float(settings["unconfigured_retry_s"]),
        served_after_s=float(settings["unconfigured_served_after_s"]),
        report=unconfigured_reporter(
            settings,
            environ,
            Path(
                args.state_dir
                or Path(args.registry_root or ".") / ".onex_state" / "temporal-worker"
            ),
        ),
    )


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
