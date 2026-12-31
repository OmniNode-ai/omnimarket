# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerLabWorkUnitEffect -- one heavy command at one pushed commit, on the
pool host this process runs on (OMN-20105).

Canonical def-B handler: ``handle(request: ModelLabWorkUnitRequest) ->
ModelLabWorkUnitReceipt``. No ``Plugin*`` base, no envelope type.

THE OUTPUT OF A RECEIPT (OMN-28657). This handler owns the one place a log is
read for a receipt and the one place a receipt gets its ``output_facts``: after
a run (the runner calls ``build_output``), on a refusal, and for a unit that was
never answered (``unanswered``). A request that names no byte count gets the
message it always got.

A request that names a byte count is always answered with facts. When the record
of the producer cannot carry that many, the count is lowered and ``detail`` names
it; when that record limit was never read, no output is sent and ``detail`` says
so.

THE STACK OF A RUN (OMN-28167). A unit runs under its own compose project. When
it ends, however it ends, the containers of that run and of every lab run that is
over are stopped, never removed (the contract's ``run_stacks``).

TRUST BOUNDARY. Anyone who can publish to the command topic can ask a pool
host to run a command, so before anything is fetched the handler refuses, with
a typed ``refused`` receipt:

* a unit addressed to another host (the serve process filters these out before
  the handler, so this is the second line, not the first);
* a repository owner outside ``allowed_owners``;
* a test command whose named test files have more recorded seconds than its
  time limit can cover, judged on the checked-out commit before the command
  starts (the contract's ``recorded_time``);
* an executable outside ``allowed_executables`` (the first argv word, by base
  name). The default set covers tests, builds, lint and lab-model code drafts
  (crush, claude). A leading ``env NAME=value ...`` is parsed into the unit's
  environment and the first word after it is the one checked; ``env`` itself is
  never allowed to run anything else. There is no Codex (operator ruling 2026-09-29). It holds
  no shell, but ``python`` and ``uv run`` execute whatever the repository at
  that sha holds, so the allowlist bounds the tool, not the code. The real
  boundary is who can publish to the command topic: the broker, and the owner
  check above (only code from the allowed GitHub owners is fetched).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import pwd
import re
import shlex
import shutil
import signal
import socket
import subprocess
import time
import tomllib
from collections.abc import Mapping, Sequence
from importlib.resources import files
from pathlib import Path, PurePosixPath
from typing import Literal

import yaml
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.handlers.delegation_scenario_settings import (
    ProtocolSettingStore,
    SecretStoreSettingsReader,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_output import (
    ModelLabWorkOutputCut,
    ModelLabWorkOutputCutRequest,
    ModelLabWorkReceiptOutputRequest,
    ModelProducerCeiling,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_run_stacks import (
    ModelLabWorkRunStacks,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    MAX_TAIL_CHARS,
    EnumLabWorkExecution,
    EnumLabWorkUnitStatus,
    ModelLabWorkOutputFacts,
    ModelLabWorkRecordedTime,
    ModelLabWorkTimeLimitStop,
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
    split_env_prefix,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_shell_work_runner import (
    LocalShellLabWorkExecutor,
    ProtocolLabWorkRunner,
    load_test_run_config,
)

logger = logging.getLogger(__name__)

_SHORTENED = " [shortened]"
#: The bytes of one character that may stand before the slice: a UTF-8 character
#: is at most four bytes, so at most three of them precede a cut inside it.
_LEAD_BYTES = len("\U0010ffff".encode("utf-8")) - 1


def _tail(path: Path) -> str:
    """Today's message: the last ``MAX_TAIL_CHARS`` characters of the log. The
    read names its length, so a log that grows after sizing loads no more."""
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            handle.seek(max(0, size - MAX_TAIL_CHARS * 2))
            text = handle.read(MAX_TAIL_CHARS * 2).decode("utf-8", errors="replace")
    except OSError:
        return ""
    return text[-MAX_TAIL_CHARS:]


def _size(path: Path) -> int | None:
    try:
        return path.stat().st_size
    except OSError:
        return None


def _wire_size(receipt: ModelLabWorkUnitReceipt) -> int:
    """The bytes of the receipt serialized as the bus serializes it."""
    return len(json.dumps(receipt.model_dump(mode="json")).encode("utf-8"))


def _rebuilt(
    receipt: ModelLabWorkUnitReceipt, **changes: object
) -> ModelLabWorkUnitReceipt:
    """``receipt`` with ``changes``, validated again (``model_copy`` would not)."""
    return ModelLabWorkUnitReceipt.model_validate({**dict(receipt), **changes})


def load_time_limit_stop() -> ModelLabWorkTimeLimitStop:
    contract = files("omnimarket.nodes.node_lab_work_unit_effect") / "contract.yaml"
    data = yaml.safe_load(contract.read_text(encoding="utf-8"))
    return ModelLabWorkTimeLimitStop.model_validate(data["time_limit_stop"])


def load_recorded_time() -> ModelLabWorkRecordedTime:
    contract = files("omnimarket.nodes.node_lab_work_unit_effect") / "contract.yaml"
    data = yaml.safe_load(contract.read_text(encoding="utf-8"))
    return ModelLabWorkRecordedTime.model_validate(data["recorded_time"])


def load_run_stacks() -> ModelLabWorkRunStacks:
    contract = files("omnimarket.nodes.node_lab_work_unit_effect") / "contract.yaml"
    data = yaml.safe_load(contract.read_text(encoding="utf-8"))
    return ModelLabWorkRunStacks.model_validate(data["run_stacks"])


def _live_run_ids(variables: Sequence[str]) -> frozenset[str] | None:
    """The run ids, lower-cased, that a live process carries in one of
    ``variables``; None where there is no /proc to read them from."""
    if not Path("/proc/self/environ").exists():
        return None
    names = tuple(f"{name}=".encode() for name in variables)
    found: set[str] = set()
    for entry in Path("/proc").glob("[0-9]*"):
        with contextlib.suppress(OSError):
            for item in (entry / "environ").read_bytes().split(b"\0"):
                if item.startswith(names):
                    value = item.split(b"=", 1)[1]
                    found.add(value.decode("utf-8", errors="replace").lower())
    return frozenset(found)


#: pytest options that run only part of the files named, or none of them.
_SELECTING_OPTIONS = frozenset(
    {
        "-k",
        "-h",
        "--help",
        "--version",
        "--deselect",
        "--ignore-glob",
        "--lf",
        "--last-failed",
        "--sw",
        "--stepwise",
        "--co",
        "--collect-only",
        "--collectonly",
        "--fixtures",
        "--markers",
        "--setup-only",
        "--setup-plan",
        "--splits",
        "--group",
        "--testmon",
        "--picked",
    }
)
#: pytest options whose next word is their value, never a test path.
_VALUE_OPTIONS = frozenset(
    {
        "-c",
        "-o",
        "-p",
        "-r",
        "-W",
        "--rootdir",
        "--confcutdir",
        "--basetemp",
        "--timeout",
        "--timeout-method",
        "--maxfail",
        "--tb",
        "--durations",
        "--durations-path",
        "--junitxml",
        "--cov",
        "--cov-report",
        "--cov-config",
        "--cov-fail-under",
        "--dist",
        "--import-mode",
        "--log-level",
        "--override-ini",
        "--color",
        "--capture",
        "--maxschedchunk",
        "--max-worker-restart",
    }
)


#: pytest's short flags that take no value and can lead a bundle.
_BUNDLED_FLAGS = frozenset("xvqsl")


def _pytest_words(
    command: Sequence[str], tree: Path, env: Mapping[str, str]
) -> list[str] | None:
    """The words pytest reads: the repository's ``addopts``, ``PYTEST_ADDOPTS``,
    then the command's own. None: no pytest run that can be read."""
    start = next(
        (
            index + 1
            for index, word in enumerate(command)
            if PurePosixPath(word).name == "pytest"
            and (index == 0 or command[index - 1] != "--with")
        ),
        None,
    )
    # A run from another folder names paths the record does not hold.
    if start is None or any(w.startswith("--directory") for w in command[:start]):
        return None
    addopts: object = ""
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
        project = tomllib.loads((tree / "pyproject.toml").read_text(encoding="utf-8"))
        addopts = project["tool"]["pytest"]["ini_options"]["addopts"]
    try:
        configured = (
            [str(word) for word in addopts]
            if isinstance(addopts, list)
            else shlex.split(str(addopts))
        )
        return [
            *configured,
            *shlex.split(env.get("PYTEST_ADDOPTS", "")),
            *command[start:],
        ]
    except ValueError:
        return None


def _named_tests(
    words: Sequence[str], env: Mapping[str, str], markers: Sequence[str]
) -> tuple[list[str], list[str], int] | None:
    """The paths named, the paths ignored and the workers; None: not judged."""
    named: list[str] = []
    ignored: list[str] = []
    workers = "0"
    distributed = True
    rest = list(words)
    while rest:
        word = rest.pop(0)
        if word == "--":
            named.extend(rest)
            break
        if not word.startswith("-") or word == "-":
            named.append(word)
            continue
        # ``-xvk one`` is ``-x -v -k one``.
        if len(word) > 2 and word[1] in _BUNDLED_FLAGS:
            rest.insert(0, f"-{word[2:]}")
            continue
        if word.startswith("--"):
            option, joined, value = word.partition("=")
        else:
            option, value = word[:2], word[2:].removeprefix("=")
            joined = value
        if option in _SELECTING_OPTIONS:
            return None
        takes = option in _VALUE_OPTIONS | {"-n", "-m", "--numprocesses", "--ignore"}
        # ``--cov`` alone takes no value: an option after it stays an option.
        if takes and not joined and rest and not rest[0].startswith("-"):
            value = rest.pop(0)
        if option in ("-n", "--numprocesses"):
            workers = value
        elif option == "-m" and value not in markers:
            return None
        elif option == "--ignore":
            ignored.append(value)
        elif option == "-p" and value == "no:xdist":
            distributed = False
    if workers in ("auto", "logical"):
        workers = env.get("PYTEST_XDIST_AUTO_NUM_WORKERS") or str(os.cpu_count() or 1)
    if not workers.isdecimal():
        return None
    return named, ignored, max(int(workers), 1) if distributed else 1


def _under(path: str, named: str, tree: Path) -> bool:
    """Whether the recorded file ``path`` is the path ``named`` or lies under it."""
    if os.path.isabs(named):
        named = os.path.relpath(os.path.realpath(named), os.path.realpath(tree))
    named = os.path.normpath(named)
    return named == "." or path == named or path.startswith(f"{named}/")


def _recorded_seconds(tree: Path, record_path: str) -> dict[str, float]:
    """The repository's recorded seconds per test file; empty when it keeps none.

    The main record and the per-file entries of the ``<stem>.d`` folder beside
    it, read as the hand-over check reads them. A file that cannot be read is
    left out, so the sum only gets smaller.
    """
    main = tree / record_path
    seconds: dict[str, float] = {}
    for path in (main, *sorted(main.with_suffix(".d").glob("*.json"))):
        if not path.is_file():
            continue
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
            seconds.update(
                {k: float(v) for k, v in document.items() if isinstance(v, int | float)}
            )
        except (OSError, ValueError, AttributeError) as exc:
            logger.warning(
                "recorded test times: %s not read: %s", path.name, type(exc).__name__
            )
    return seconds


def _unit_processes(
    marker: bytes, known: dict[int, str], group: int | None = None
) -> dict[int, tuple[str, int]]:
    """pid -> (start time, process group) of every live process of one unit.

    A process is the unit's when it carries the unit's id in its environment (a
    child in a session or scope of its own inherits it, also once its parent has
    gone), when it was already found (same pid, same start time), when it is in
    ``group``, or when its parent is the unit's. Empty where there is no /proc.
    """
    table: dict[int, tuple[int, int, str]] = {}
    found: set[int] = set()
    for entry in Path("/proc").glob("[0-9]*"):
        try:
            fields = (entry / "stat").read_text(errors="replace").rsplit(")", 1)[1]
        except OSError:
            continue
        state, ppid, pgrp, *rest = fields.split()
        if state == "Z":
            continue
        pid, start = int(entry.name), rest[16]
        table[pid] = (int(ppid), int(pgrp), start)
        if known.get(pid) == start or int(pgrp) == group:
            found.add(pid)
            continue
        with contextlib.suppress(OSError):
            if marker in (entry / "environ").read_bytes().split(b"\0"):
                found.add(pid)
    while True:
        children = {
            pid for pid, row in table.items() if row[0] in found and pid not in found
        }
        if not children:
            break
        found |= children
    found.discard(os.getpid())
    return {pid: (table[pid][2], table[pid][1]) for pid in found}


def _send(pids: list[int], signum: signal.Signals) -> None:
    for pid in pids:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, signum)


DEFAULT_ALLOWED_OWNERS: frozenset[str] = frozenset({"OmniNode-ai"})
DEFAULT_ALLOWED_EXECUTABLES: frozenset[str] = frozenset(
    {
        "uv",
        "uvx",
        "pytest",
        "python",
        "python3",
        "ruff",
        "mypy",
        "pre-commit",
        "npm",
        "npx",
        "pnpm",
        "make",
        "cargo",
        "crush",
        "claude",
        "onex",
    }
)

#: Construction reads nothing; a read logs in through the host's own store identity.
_STORE_READER = SecretStoreSettingsReader()


class HandlerLabWorkUnitEffect:
    """EFFECT handler: run one lab work unit addressed to this host."""

    def __init__(
        self,
        host_name: str | None = None,
        runner: ProtocolLabWorkRunner | None = None,
        *,
        allowed_owners: frozenset[str] = DEFAULT_ALLOWED_OWNERS,
        allowed_executables: frozenset[str] = DEFAULT_ALLOWED_EXECUTABLES,
        settings_store: ProtocolSettingStore = _STORE_READER,
        stack_docker: str | None = None,  # None: no stack is read or stopped
    ) -> None:
        # The pool name comes from the serve command line (a deployment fact);
        # a bare construction falls back to this machine's short host name.
        self._host = host_name or socket.gethostname().split(".", 1)[0]
        self._runner = runner or LocalShellLabWorkExecutor()
        self._owners = allowed_owners
        self._executables = allowed_executables
        self._settings_store = settings_store
        self._stack_docker = stack_docker

    @classmethod
    def serving(
        cls,
        bus: object,
        host_name: str,
        work_root: Path | None,
        *,
        allowed_owners: tuple[str, ...],
        allowed_executables: tuple[str, ...],
    ) -> HandlerLabWorkUnitEffect:
        """The handler of a serve process: its runner holds the record limit of
        the producer that was really opened on ``bus``."""
        return cls(
            host_name,
            LocalShellLabWorkExecutor(work_root, ceiling=cls.producer_ceiling(bus)),
            allowed_owners=frozenset(allowed_owners),
            allowed_executables=frozenset(allowed_executables),
            stack_docker=load_run_stacks().executable,
        )

    @staticmethod
    def producer_ceiling(bus: object) -> ModelProducerCeiling | None:
        """The opened bus's own record limit; in memory has none; None: unread."""
        if isinstance(bus, EventBusInmemory):
            return ModelProducerCeiling(max_request_size=None)
        size = getattr(getattr(bus, "config", None), "max_request_size", None)
        if not isinstance(size, int):
            return None
        return ModelProducerCeiling(max_request_size=size)

    @property
    def handler_type(self) -> Literal["NODE_HANDLER"]:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> Literal["EFFECT"]:
        return "EFFECT"

    @property
    def host_name(self) -> str:
        return self._host

    @staticmethod
    def unit_environment(
        request: ModelLabWorkUnitRequest, uv_python_install_dir: str
    ) -> dict[str, str]:
        """Host-owned values applied after the command's environment assignments."""
        if not uv_python_install_dir.strip():
            raise ValueError("uv_python_install_dir must name a directory")
        # HOME can be temporary. Resolve the account's path, including any
        # shared uv directory reached through a symlink, before starting the unit.
        home = Path(pwd.getpwuid(os.getuid()).pw_dir)
        return {
            "UV_PYTHON_INSTALL_DIR": str((home / uv_python_install_dir).resolve()),
            "LAB_WORK_UNIT_ID": request.work_unit_id,
            "LAB_WORK_SHA": request.commit_sha,
            "LAB_WORK_REPO": request.repo,
            "LAB_WORK_LANE": request.lane,
            # The unit's own compose project, so its stack is stopped by name.
            "COMPOSE_PROJECT_NAME": HandlerLabWorkUnitEffect.run_stack_project(
                request.work_unit_id, load_run_stacks().project_prefix
            ),
        }

    @staticmethod
    def run_stack_project(run_id: str, prefix: str) -> str:
        """The compose project of one run, in the characters compose accepts."""
        return re.sub(r"[^a-z0-9_-]", "-", f"{prefix}{run_id}".lower())

    async def handle(self, request: ModelLabWorkUnitRequest) -> ModelLabWorkUnitReceipt:
        refusal = self.refusal(request)
        if refusal is not None:
            return refusal
        note = ""
        try:
            receipt = await self._run_unit(request)
        finally:
            # Also when the run was cut short: the daemon keeps a stack up.
            if self._stack_docker is not None:
                note = await asyncio.to_thread(
                    self.stop_run_stacks, request.work_unit_id
                )
        if not note:
            return receipt
        detail = "; ".join(part for part in (note, receipt.detail) if part)
        return _rebuilt(receipt, detail=self.bounded_detail(detail))

    async def _run_unit(
        self, request: ModelLabWorkUnitRequest
    ) -> ModelLabWorkUnitReceipt:
        if not self._is_test_run(request):
            return await asyncio.to_thread(self._runner.run, request, self._host)
        budget = await self._stored_budget()
        if budget is None:
            receipt = await asyncio.to_thread(self._runner.run, request, self._host)
            detail = "; ".join(
                part
                for part in (receipt.detail, "file-entry budget not stored")
                if part
            )
            return receipt.model_copy(update={"detail": detail})
        return await asyncio.to_thread(
            self._runner.run, request, self._host, file_entry_budget=budget
        )

    @classmethod
    def prepare_unit(
        cls,
        request: ModelLabWorkUnitRequest,
        tree: Path,
        tmp_dir: Path,
        env: dict[str, str],
        *,
        pytest_addopts: str,
        uv_python_install_dir: str,
    ) -> str:
        """Fill ``env`` with what the unit's command runs under, and return why
        the command must not be started; empty when it may."""
        unit_env, command = split_env_prefix(request.argv)
        env.update(unit_env)
        # pytest reads its own temp root before TMPDIR.
        env["TMPDIR"] = env["PYTEST_DEBUG_TEMPROOT"] = str(tmp_dir)
        env["PYTEST_ADDOPTS"] = (
            f"{env.get('PYTEST_ADDOPTS', '')} {pytest_addopts}".strip()
        )
        env.update(cls.unit_environment(request, uv_python_install_dir))
        return cls.recorded_time_refusal(command, tree, env, request.timeout_seconds)

    @staticmethod
    def recorded_time_refusal(
        command: Sequence[str],
        tree: Path,
        env: Mapping[str, str],
        timeout_seconds: int,
    ) -> str:
        """Why the time limit cannot cover the test files ``command`` names in
        the checked-out ``tree``; empty when it can, or nothing can be judged.

        The sum holds only the files the repository has a record for, so it is
        never more than the run takes on the recording runner.
        """
        words = _pytest_words(command, tree, env)
        if words is None:
            return ""
        settings = load_recorded_time()
        read = _named_tests(words, env, settings.recorded_marker_expressions)
        if read is None:
            return ""
        named, ignored, workers = read
        # A node id (``file::test``) runs part of its file.
        named = [path for path in named if path and "::" not in path]
        if not named:
            return ""
        record = _recorded_seconds(tree, settings.record_path)
        judged = [
            seconds
            for path, seconds in record.items()
            if any(_under(path, one, tree) for one in named)
            and not any(_under(path, one, tree) for one in ignored if one)
            and (tree / path).is_file()
        ]
        total = sum(judged)
        if total / workers <= timeout_seconds:
            return ""
        return (
            f"the {len(judged)} named test files have {total:.0f} recorded seconds, "
            f"{total / workers:.0f} on {workers} worker(s), over the unit's time "
            f"limit of {timeout_seconds} seconds; the command was not started. "
            "Name fewer files or raise the limit"
        )

    @staticmethod
    def run_stacks_over(
        listing: str,
        ended_run_id: str,
        live_run_ids: frozenset[str] | None,
        settings: ModelLabWorkRunStacks,
    ) -> list[str]:
        """The ids of the listed containers that are to be stopped."""
        patterns = settings.run_id_patterns
        stopped: list[str] = []
        for line in listing.splitlines():
            parts = line.split("|")
            if len(parts) != 3:
                continue
            container_id, project, working_dir = parts
            if any(
                project.startswith(prefix)
                for prefix in settings.protected_project_prefixes
            ):
                continue
            if ended_run_id and (
                project
                == HandlerLabWorkUnitEffect.run_stack_project(
                    ended_run_id, settings.project_prefix
                )
                or re.search(rf"/runs/{re.escape(ended_run_id)}(/|$)", working_dir)
            ):
                stopped.append(container_id)
                continue
            named: list[tuple[str, str | None]] = []
            if project.startswith(settings.project_prefix):
                rest = project[len(settings.project_prefix) :]
                if any(re.fullmatch(pattern, rest) for pattern in patterns):
                    named.append((rest.lower(), None))
            segments = working_dir.split("/")
            for index, segment in enumerate(segments[:-1]):
                if segment != "runs" or index == 0:
                    continue
                name = segments[index + 1]
                if name and any(
                    re.fullmatch(pattern, name, re.IGNORECASE) for pattern in patterns
                ):
                    named.append((name.lower(), "/".join(segments[: index + 2])))
            if not named:
                continue
            if live_run_ids is not None:
                if not any(run_id in live_run_ids for run_id, _ in named):
                    stopped.append(container_id)
            else:
                folders = [folder for _, folder in named if folder is not None]
                if folders and all(
                    not Path(folder).exists() and Path(folder).parent.is_dir()
                    for folder in folders
                ):
                    stopped.append(container_id)
        return stopped

    def stop_run_stacks(self, ended_run_id: str) -> str:
        """Stop the containers of the run that ended and of every run that is
        over; what was done, empty when there was nothing to stop."""
        docker = self._stack_docker
        if docker is None:
            return ""
        settings = load_run_stacks()
        if shutil.which(docker) is None:
            return ""

        def call(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [docker, *args],
                capture_output=True,
                text=True,
                timeout=settings.command_timeout_seconds,
                check=False,
            )

        try:
            listed = call(*settings.list_args)
            if listed.returncode != 0:
                logger.warning("lab run stacks not read: exit %s", listed.returncode)
                return ""
            ids = self.run_stacks_over(
                listed.stdout,
                ended_run_id,
                _live_run_ids(settings.run_id_variables),
                settings,
            )
            if not ids:
                return ""
            stopped = call(*settings.stop_args, *ids)
            if stopped.returncode != 0:
                logger.warning("lab run stacks not stopped: %s", ids)
                return f"{len(ids)} container(s) of a test stack did not stop"
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("lab run stacks not read or stopped: %s", type(exc).__name__)
            return ""
        logger.info("lab run stacks: stopped %s", ids)
        return f"stopped {len(ids)} container(s) of a test stack"

    @staticmethod
    def stop_unit(process: subprocess.Popen[bytes], work_unit_id: str) -> None:
        """End every process of a unit that reached a limit, before its folder is
        removed (OMN-28657).

        The process group gets SIGTERM first: a lane guard in it stops its own
        scope and writes its end line to the log. What is left after the
        contract's grace is killed.
        """
        stop = load_time_limit_stop()
        marker = f"LAB_WORK_UNIT_ID={work_unit_id}".encode()
        # Read while the parents are alive; the group id is the unit's until reaped.
        live = _unit_processes(marker, {}, group=process.pid)
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGTERM)
        _send(
            [pid for pid, (_, pgrp) in live.items() if pgrp != process.pid],
            signal.SIGTERM,
        )
        known = {pid: start for pid, (start, _) in live.items()}
        kill_at = time.monotonic() + stop.grace_seconds
        give_up_at = kill_at + stop.grace_seconds
        while time.monotonic() < give_up_at:
            exited = process.poll() is not None
            live = _unit_processes(marker, known)
            if exited and not live:
                break
            known.update({pid: start for pid, (start, _) in live.items()})
            if time.monotonic() >= kill_at:
                _send(list(live), signal.SIGKILL)
                process.kill()
            time.sleep(stop.poll_seconds)
        else:
            logger.warning(
                "lab work unit %s: processes still running after SIGKILL: %s",
                work_unit_id,
                sorted(live),
            )
        # Without /proc the group is all that can be found.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()

    @staticmethod
    def _is_test_run(request: ModelLabWorkUnitRequest) -> bool:
        return request.kind == "test" or any(
            PurePosixPath(word).name == "pytest" for word in request.argv
        )

    async def _stored_budget(self) -> int | None:
        try:
            setting = load_test_run_config().file_entry_budget_setting
            secret = await self._settings_store.read(setting.folder, setting.key)
        except Exception as exc:
            logger.warning("file-entry budget not read: %s", type(exc).__name__)
            return None
        if secret is None:
            return None
        try:
            value = int(secret.get_secret_value().strip())
        except ValueError:
            return None
        return value if value > 0 else None

    def refusal(
        self, request: ModelLabWorkUnitRequest
    ) -> ModelLabWorkUnitReceipt | None:
        reason = ""
        owner = request.repo.split("/", 1)[0]
        # ``env NAME=value ... <command>`` runs <command> with the assignments in
        # its environment: the allowlist judges <command>, never ``env`` itself.
        _, command = split_env_prefix(request.argv)
        exe = PurePosixPath(command[0]).name if command else ""
        if request.target_host != self._host:
            reason = (
                f"addressed to {request.target_host!r}, this host is {self._host!r}"
            )
        elif owner not in self._owners:
            reason = (
                f"repository owner {owner!r} is not one this host runs "
                f"(allowed: {sorted(self._owners)})"
            )
        elif not command:
            reason = "env names no command to run after its assignments"
        elif exe not in self._executables:
            reason = (
                f"executable {exe!r} is not one this host runs "
                f"(allowed: {sorted(self._executables)})"
            )
        if not reason:
            return None
        logger.warning("lab work unit %s refused: %s", request.work_unit_id, reason)
        detail = f"{reason}; nothing was fetched or run"
        asked = request.receipt_output_bytes
        if asked is not None:
            # A refusal is answered as one, never as a failure to build it.
            detail = self.bounded_detail(detail)
        refused = ModelLabWorkUnitReceipt(
            work_unit_id=request.work_unit_id,
            target_host=request.target_host,
            host=self._host,
            repo=request.repo,
            commit_sha=request.commit_sha,
            lane=request.lane,
            kind=request.kind,
            status=EnumLabWorkUnitStatus.REFUSED,
            detail=detail,
        )
        return self.not_started(refused, asked)

    @staticmethod
    def cut(request: ModelLabWorkOutputCutRequest) -> ModelLabWorkOutputCut:
        """The slice of a log window that is sent, and its counts."""
        window = request.window
        lead = request.lead
        source_size = request.source_size

        start = lead

        # Only move forward if start falls inside a valid UTF-8 character
        # that begins before start.
        if start > 0:
            for i in range(start - 1, max(start - 4, -1), -1):
                byte = window[i]
                if byte < 0x80:
                    break
                if byte >= 0xC0:
                    if byte >= 0xF0:
                        char_len = 4
                    elif byte >= 0xE0:
                        char_len = 3
                    else:
                        char_len = 2
                    char_end = i + char_len
                    # Only a complete, strictly decodable character moves the
                    # start: a lone or cut-off lead byte stays and is escaped.
                    whole = window[i:char_end].decode("utf-8", errors="ignore")
                    if char_end > start and len(whole.encode("utf-8")) == char_len:
                        start = char_end
                    break

        slice_bytes = window[start:]
        sent_source_bytes = len(window) - start
        omitted_source_bytes = source_size - sent_source_bytes

        try:
            output = slice_bytes.decode("utf-8")
            representation = "utf-8"
        except UnicodeDecodeError:
            output = slice_bytes.decode("utf-8", errors="backslashreplace")
            representation = "utf-8+escaped"

        return ModelLabWorkOutputCut(
            output=output,
            sent_source_bytes=sent_source_bytes,
            omitted_source_bytes=omitted_source_bytes,
            representation=representation,
        )

    @classmethod
    def build_output(
        cls, request: ModelLabWorkReceiptOutputRequest
    ) -> ModelLabWorkUnitReceipt:
        """The receipt of a unit the runner ran or could not run, with the
        output its request is answered with."""
        log, asked = request.log, request.requested_bytes
        if asked is not None and not request.started:
            # No log of this unit exists yet: one at this path is an earlier run's.
            return cls.not_started(request.receipt, asked)
        log_path = str(log) if log.exists() else ""
        if asked is None:
            return _rebuilt(request.receipt, log_path=log_path, output_tail=_tail(log))
        return cls._with_end(request.receipt, log, log_path, asked, request.ceiling)

    @classmethod
    def not_started(
        cls, receipt: ModelLabWorkUnitReceipt, requested_bytes: int | None
    ) -> ModelLabWorkUnitReceipt:
        """``receipt`` of a unit whose process never started: with facts that say
        so for a request that named a byte count."""
        if requested_bytes is None:
            return receipt
        return _rebuilt(
            receipt,
            output_facts=ModelLabWorkOutputFacts(
                execution=EnumLabWorkExecution.NOT_STARTED
            ),
        )

    @staticmethod
    def next_count(count: int, used: int, base: int, budget: int) -> int:
        """The source bytes to try after ``count`` of them made a record of
        ``used`` bytes, over ``budget``; ``base`` of those are not output."""
        room = budget - base
        if room <= 0:
            return 0
        return room * count // (used - base)

    @staticmethod
    def lowered_note(
        asked: int, given: int, ceiling: ModelProducerCeiling | None
    ) -> str:
        """What a receipt says when it gives less than the count that was named."""
        why = (
            "the producer's record limit could not be read"
            if ceiling is None
            else "the receipt must fit the producer's record limit"
        )
        return f"receipt_output_bytes {asked} lowered to {given}: {why}"

    @staticmethod
    def bounded_detail(detail: str) -> str:
        """``detail`` cut to the receipt's own length for that field, saying so."""
        limit: int = next(
            item.max_length
            for item in ModelLabWorkUnitReceipt.model_fields["detail"].metadata
            if hasattr(item, "max_length")
        )
        if len(detail) <= limit:
            return detail
        return detail[: limit - len(_SHORTENED)] + _SHORTENED

    @classmethod
    def unanswered(
        cls, request: ModelLabWorkUnitRequest, detail: str
    ) -> ModelLabWorkUnitReceipt:
        """The receipt a caller builds when no receipt of the unit can be read:
        whether its process started is unknown."""
        facts = None
        if request.receipt_output_bytes is not None:
            facts = ModelLabWorkOutputFacts(execution=EnumLabWorkExecution.UNKNOWN)
        return ModelLabWorkUnitReceipt(
            work_unit_id=request.work_unit_id,
            target_host=request.target_host,
            host="",
            repo=request.repo,
            commit_sha=request.commit_sha,
            lane=request.lane,
            kind=request.kind,
            status=EnumLabWorkUnitStatus.INFRA_ERROR,
            detail=detail[:2000],
            output_facts=facts,
        )

    @classmethod
    def _with_end(
        cls,
        receipt: ModelLabWorkUnitReceipt,
        log: Path,
        log_path: str,
        asked: int,
        ceiling: ModelProducerCeiling | None,
    ) -> ModelLabWorkUnitReceipt:
        """A started unit's receipt with the end of its output and the counts. A
        log that cannot be read whole from the sized window gives no counts."""
        unread = _rebuilt(
            receipt,
            log_path=log_path,
            output_facts=ModelLabWorkOutputFacts(
                execution=EnumLabWorkExecution.STARTED
            ),
        )
        size = _size(log)
        if size is None:
            return unread
        wanted = min(asked, size)
        # One half of the record is for the receipt; the other half stays for the
        # envelope, the key and the headers. A source byte is never shorter on
        # the wire, so no more than the budget is ever read.
        budget: int | None = None
        count = 0
        if ceiling is not None:
            if ceiling.max_request_size is None:
                count = wanted
            else:
                budget = ceiling.max_request_size // 2
                count = min(wanted, budget)
        offset = size - count
        lead = min(_LEAD_BYTES, offset)
        try:
            with log.open("rb") as handle:
                handle.seek(offset - lead)
                window = handle.read(count + lead)
        except OSError:
            return unread
        if len(window) != count + lead:  # shrunk after sizing: claim nothing
            return unread

        def answer(given: int) -> ModelLabWorkUnitReceipt:
            before = min(_LEAD_BYTES, size - given)
            cut = cls.cut(
                ModelLabWorkOutputCutRequest(
                    window=window[len(window) - given - before :],
                    lead=before,
                    source_size=size,
                )
            )
            detail = receipt.detail
            if given < wanted:
                note = cls.lowered_note(asked, given, ceiling)
                detail = cls.bounded_detail(
                    "; ".join(part for part in (note, detail) if part)
                )
            return _rebuilt(
                receipt,
                log_path=log_path,
                detail=detail,
                output_tail=cut.output,
                output_facts=ModelLabWorkOutputFacts(
                    execution=EnumLabWorkExecution.STARTED,
                    source_bytes=size,
                    sent_source_bytes=cut.sent_source_bytes,
                    omitted_source_bytes=cut.omitted_source_bytes,
                    representation=cut.representation,
                ),
            )

        built = answer(count)
        if budget is None or count == 0 or _wire_size(built) <= budget:
            return built
        base = _wire_size(answer(0))
        while count and _wire_size(built) > budget:
            count = cls.next_count(count, _wire_size(built), base, budget)
            built = answer(count)
        return built


__all__ = [
    "DEFAULT_ALLOWED_EXECUTABLES",
    "DEFAULT_ALLOWED_OWNERS",
    "HandlerLabWorkUnitEffect",
]
