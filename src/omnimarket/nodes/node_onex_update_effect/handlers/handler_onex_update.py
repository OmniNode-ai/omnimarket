# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Update the uv-installed customer package omninode-onex (OMN-25070).

uv prepares the new version in a folder beside the installed one. It is checked
there, by reading that environment and loading its own commands, and takes the
place of the installed one in one step: until then the installed onex works, and
an update that is stopped or fails changes nothing (OMN-26620 AC228).

The running command lives in the environment that is replaced, so everything it
needs is imported before. Settings and login live in ``~/.onex``; the only file
written there is ``install.log``, which holds uv's own lines and the package
changes, as the installer's does (OMN-25070 amendment 6, AC32).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from importlib.metadata import distributions
from pathlib import Path
from typing import IO

import httpx
from omnibase_core.errors.model_onex_error import ModelOnexError
from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from omnimarket.config.service_endpoints import service_endpoint_url
from omnimarket.handlers.adapter_terminal_environment import terminal_environment
from omnimarket.handlers.cli_failure import say
from omnimarket.handlers.container.container_overlay_dependencies import (
    packaged_contract_value,
)
from omnimarket.handlers.tool_environment_swap import (
    only_installation,
    put_in_place,
    recorded_commands,
)
from omnimarket.models.install_address import INSTALL_LINE
from omnimarket.models.onex_update import (
    EnumOnexUpdateStatus,
    ModelOnexUpdateRequest,
    ModelOnexUpdateStep,
)
from omnimarket.nodes.node_onex_update_effect.models.model_onex_update import (
    EnumOnexDashboardAfterUpdate,
    ModelOnexPinChange,
    ModelOnexUpdatePlan,
    ModelOnexUpdateResult,
)

# Equal to packages/omninode-onex/installer.json; a test holds them together.
PACKAGE = "omninode-onex"
PYTHON = "3.12"
UV_MIN_VERSION = "0.8.0"

#: Where onex update sends people to read what changed; equal to the
#: installer's docs_url in packages/omninode-onex/installer.json (a test).
DOCS_URL = service_endpoint_url("omninode.docs_url")
#: Where uv's lines and the package changes go, as the installer writes them.
LOG_NAME = "install.log"
_CARRIED_KEYS = frozenset({"name", "specifier", "extras"})
#: The folder a new version is prepared in, with the number of the process that made it.
_ASIDE = "onex-update-"
_BOUNDS = packaged_contract_value(
    "omnimarket.nodes.node_onex_update_effect", "update_bounds"
)
#: What a stopped program gets to end by itself before it is ended by force.
_END_SECONDS: float = _BOUNDS["end_seconds"]
#: After this many seconds an update says why it takes so long, once.
_LONG_SECONDS: float = _BOUNDS["explain_after_seconds"]
#: How long a running program is waited for before a stop is looked at again.
_LOOK_SECONDS: float = _BOUNDS["look_every_seconds"]
#: A file of more than a megabyte, as uv names it when its download starts and ends. A
#: Python has "(download)" in its name.
_LARGE_FILE = re.compile(
    r"^\s*Download(?:ing|ed) (.+?)(?: \(([\d.]+)([KMG])iB\))?$", re.MULTILINE
)
_MEGABYTES = {"K": 1 / 1024, "M": 1.0, "G": 1024.0}
_COLOUR = re.compile(r"\x1b\[[0-9;]*m")

# Loads every command onex lists, in the installed environment's own python.
# `onex --help` cannot do this: it prints declared help without importing. The
# installer carries the same text; a test holds them together.
COMMAND_LOAD_PROBE = """import sys
import click
from omnibase_core.cli.cli_commands import cli

ctx = click.Context(cli, info_name="onex")
for name in cli.list_commands(ctx):
    try:
        found = cli.get_command(ctx, name)
    except Exception as error:
        sys.exit(f"onex {name} cannot load: {type(error).__name__}: {error}")
    if found is None:
        sys.exit(f"onex {name} cannot load: it is listed but not found")
"""


class OnexUpdateRefusedError(ModelOnexError):
    """An update that stopped, with one plain onex sentence in ``message``.

    Every refusal the update raises itself is plain (OMN-26620 amendment 25, AC168), so the
    command shows ``message`` as it is. What was observed (a path, another program's stderr, a
    URL) is in ``detail``, for ~/.onex/logs/onex.log and never for the screen. A
    ``ModelOnexError`` that is not this one is not known to be plain: the command shows its
    generic sentence and logs the text.
    """

    def __init__(self, message: str, *, detail: str = "") -> None:
        super().__init__(message)
        self.detail = detail


def step_of(said: str) -> tuple[int, str]:
    """How far uv is, by the lines it has written: a percentage and the step in words.

    Nothing here follows the clock. When uv says something that is not known here, the step
    is only "Installing".
    """
    sizes: dict[str, float] = {}
    ready: set[str] = set()
    for name, number, unit in _LARGE_FILE.findall(said):
        if number:
            sizes[name] = float(number) * _MEGABYTES[unit]
        else:
            ready.add(name)
    done = [size for name, size in sizes.items() if name in ready]
    if re.search(r"^Prepared \d+ package", said, re.MULTILINE):
        return 88, say("update_step_installing")
    resolved = re.search(r"^Resolved \d+ package", said, re.MULTILINE)
    if not resolved and said.strip() and not sizes:
        return 10, say("update_step_installing")
    if not resolved and len(done) == len(sizes):  # it may have loaded a Python first
        return 5, say("update_step_reading")
    if not sizes:
        return 10, say("update_step_downloading")
    share = sum(done) / sum(sizes.values()) if resolved else 0
    return 10 + int(75 * share), say(
        "update_step_downloading_large", done=len(done), count=len(sizes)
    )


def _open_log(path: Path) -> IO[str]:
    """The log file, or the null device when it cannot be written."""
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        return path.open("w", encoding="utf-8")
    except OSError:
        return Path(os.devnull).open("w", encoding="utf-8")


def tool_requirements(env: Path, refusal: str) -> list[dict[str, object]]:
    """What uv records the tool environment ``env`` was installed from.

    Raises ``refusal`` when uv has no record of it, or the record does not name
    omninode-onex: then the onex installer did not install it. Shared by onex
    update and onex uninstall (OMN-25070).
    """
    try:
        receipt = tomllib.loads((env / "uv-receipt.toml").read_text(encoding="utf-8"))
        requirements = list(receipt["tool"]["requirements"])
        names = {canonicalize_name(item["name"]) for item in requirements}
    except (OSError, tomllib.TOMLDecodeError, KeyError, TypeError) as error:
        raise ModelOnexError(refusal) from error
    if PACKAGE not in names:
        raise ModelOnexError(refusal)
    return requirements


def uv_tool_dirs(env: Path) -> dict[str, str]:
    """uv's tool and bin directories for the install in ``env``.

    Today's shell may lack the XDG variables the install was made with, and
    uv would then act on a second onex beside this one.
    """
    dirs = {"UV_TOOL_DIR": str(env.parent)}
    receipt = tomllib.loads((env / "uv-receipt.toml").read_text(encoding="utf-8"))
    for entry in receipt["tool"].get("entrypoints", []):
        if entry.get("name") == "onex" and entry.get("install-path"):
            dirs["UV_TOOL_BIN_DIR"] = str(Path(entry["install-path"]).parent)
    return dirs


def installed_versions(env: Path) -> dict[str, str]:
    """Each distribution installed in ``env``, by its canonical name."""
    paths = [str(path) for path in env.glob("lib/python*/site-packages")]
    return {
        canonicalize_name(found.metadata["Name"]): found.version
        for found in distributions(path=paths)
    }


def uv_data_homes(env: Path, home: Path) -> list[Path]:
    """Where the installer may have put its private uv.

    It uses the XDG data directory, which is where uv put this tool too
    (<data>/uv/tools/<package>), so a custom one is read from where this
    install is rather than from the environment of today's shell.
    """
    homes = [home / ".local" / "share"]
    parents = env.parents
    if len(parents) > 2 and (parents[0].name, parents[1].name) == ("tools", "uv"):
        homes.insert(0, parents[2])
    return homes


def dashboard_running(home: Path) -> bool:
    """Whether the dashboard onex started (~/.onex/dashboard.json) is running."""
    record = home / ".onex" / "dashboard.json"
    try:
        pid = int(json.loads(record.read_text(encoding="utf-8"))["pid"])
        if pid <= 1:
            return False
        os.kill(pid, 0)
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return True


def process_is_running(number: int) -> bool:
    """Whether a process with this number is running, whoever started it."""
    try:
        os.kill(number, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class _Report:
    """Tells the caller each step with the time since the start, and once, after a
    minute, why it takes so long and that the installed onex keeps working."""

    def __init__(
        self, installed: str, tell: Callable[[ModelOnexUpdateStep], None] | None
    ) -> None:
        self._installed = installed
        self._tell = tell or (lambda _step: None)
        self._started = time.monotonic()
        self._last: tuple[int, str, int] | None = None
        self._explained = False

    def step(self, percent: int, doing: str) -> None:
        seconds = int(time.monotonic() - self._started)
        if self._last == (percent, doing, seconds):
            return
        self._last = percent, doing, seconds
        note = ""
        if seconds >= _LONG_SECONDS and not self._explained:
            if doing == say("update_step_reading"):
                note = say("update_slow_list")
            elif doing.startswith(say("update_step_downloading")):
                note = say("update_slow_download")
        if note:
            self._explained = True
            note += "\n" + say("update_keeps_working", now=self._installed)
        self._tell(
            ModelOnexUpdateStep(
                percent=percent, doing=doing, seconds=seconds, note=note
            )
        )


class HandlerOnexUpdate:
    """Handler for ``node_onex_update_effect``."""

    def __init__(
        self, *, tool_env: Path | None = None, home: Path | None = None
    ) -> None:
        self._env = tool_env or Path(sys.prefix)
        self._home = home or Path.home()
        self._uv_ran = False

    def handle(self, request: ModelOnexUpdateRequest) -> ModelOnexUpdateResult:
        plan = self.plan(request)
        if not request.apply or plan.status is not EnumOnexUpdateStatus.UPDATE:
            return ModelOnexUpdateResult(plan=plan)
        return self.apply(request, plan)

    def plan(self, request: ModelOnexUpdateRequest) -> ModelOnexUpdatePlan:
        """The installed version against the target. Changes nothing."""
        self._requirements()
        versions = self._installed_versions()
        installed = versions.get(PACKAGE)
        if installed is None:
            raise OnexUpdateRefusedError(self._not_ours())
        index_url = request.index_url or f"{service_endpoint_url('pypi.base_url')}/pypi"
        base = f"{index_url.rstrip('/')}/{PACKAGE}"
        target = request.target or self._latest(base)
        try:
            old, new = Version(installed), Version(target)
        except InvalidVersion as error:
            raise OnexUpdateRefusedError(
                say("update_not_a_release"), detail=f"{target!r}: {error}"
            ) from error
        target = str(new)  # v1.0.1 and 1.0.1 are one release, installed as one
        if new == old:
            status = EnumOnexUpdateStatus.CURRENT
        elif new < old:
            status = EnumOnexUpdateStatus.AHEAD
        else:
            status = EnumOnexUpdateStatus.UPDATE
        changes: tuple[ModelOnexPinChange, ...] = ()
        if status is EnumOnexUpdateStatus.UPDATE:
            pins = {PACKAGE: target, **self._pins(base, target)}
            changes = tuple(
                ModelOnexPinChange(
                    name=name, installed=versions.get(name), target=version
                )
                for name, version in pins.items()
                if versions.get(name) != version
            )
        return ModelOnexUpdatePlan(
            status=status, installed=installed, target=target, changes=changes
        )

    @property
    def uv_ran(self) -> bool:
        """Whether apply got as far as running uv, so install.log has its lines."""
        return self._uv_ran

    @property
    def log_path(self) -> Path:
        """The file uv's own lines go to: ~/.onex/install.log."""
        return self._home / ".onex" / LOG_NAME

    def apply(
        self,
        request: ModelOnexUpdateRequest,
        plan: ModelOnexUpdatePlan,
        progress: Callable[[ModelOnexUpdateStep], None] | None = None,
        stop: threading.Event | None = None,
    ) -> ModelOnexUpdateResult:
        """Prepare the planned target aside, check it, and put it in place.

        ``progress`` is told each step with the time it has taken; 100 comes only when
        everything is done. ``stop`` ends the update from another thread, as Ctrl-C
        does from the terminal: the installed onex stays, and nothing else is left.
        """
        now = self._now()  # another update may have ended while the question waited
        plan = plan.model_copy(update={"installed": now or plan.installed})
        report = _Report(plan.installed, progress)
        report.step(0, say("update_step_reading"))
        command = [self._uv(), "tool", "install", "--python", PYTHON, "--no-build"]
        if request.find_links:
            command += ["--find-links", request.find_links]
        for requirement in self._added_requirements():
            command += ["--with", requirement]
        command.append(f"{PACKAGE}=={plan.target}")
        dashboard_was_running = self._dashboard_running()
        onex = str(self._env / "bin" / "onex")
        try:
            with only_installation(self._env.parent), self._aside() as aside:
                new = aside / "tools" / PACKAGE
                self._prepare(command, plan, aside, report, stop)
                report.step(92, say("update_step_checking"))
                self._check(new, plan, stop)
                put_in_place(new, self._env, self._launchers())
        except BlockingIOError as error:
            raise OnexUpdateRefusedError(
                say("update_another_runs", now=plan.installed)
            ) from error
        except FileExistsError as error:
            raise OnexUpdateRefusedError(
                say("update_launcher_taken", path=error, now=plan.installed)
            ) from error
        except OSError as error:
            folder = self._env.parent.parent
            if error.filename == str(self._launchers()):
                folder = self._launchers()
            if not self._succeeds([onex, "--version"]):
                raise OnexUpdateRefusedError(
                    say("update_not_complete", folder=self._env, line=INSTALL_LINE),
                    detail=repr(error),
                ) from error
            raise OnexUpdateRefusedError(
                say("update_cannot_write", folder=folder, now=self._now()),
                detail=repr(error),
            ) from error
        report.step(97, say("update_step_checking"))
        dashboard = EnumOnexDashboardAfterUpdate.NOT_RUNNING
        if dashboard_was_running:
            restarted = self._succeeds([onex, "dashboard", "stop"]) and self._succeeds(
                [onex, "dashboard", "start"]
            )
            dashboard = (
                EnumOnexDashboardAfterUpdate.RESTARTED
                if restarted
                else EnumOnexDashboardAfterUpdate.RESTART_FAILED
            )
        report.step(100, "")
        return ModelOnexUpdateResult(plan=plan, applied=True, dashboard=dashboard)

    def stopped(self, plan: ModelOnexUpdatePlan) -> str:
        """What to say after an update was stopped: which onex is installed now."""
        now = self._now()
        if now == plan.target:
            return say("update_stopped_late", now=now)
        return say("update_stopped", now=now)

    def remove_leftovers(self) -> None:
        """Remove what updates and installs left beside the tools that were killed."""
        tools = self._env.parent
        for left in (*tools.parent.glob(f"{_ASIDE}*"), *tools.glob(f"{_ASIDE}*")):
            owner = left.name.removeprefix(_ASIDE).removesuffix(".new")
            if owner.isdigit() and (
                int(owner) == os.getpid() or not process_is_running(int(owner))
            ):
                shutil.rmtree(left, ignore_errors=True)

    @contextlib.contextmanager
    def _aside(self) -> Iterator[Path]:
        """An empty folder on the disk of the installed onex, removed at the end."""
        self.remove_leftovers()
        tools = self._env.parent
        parent = tools.parent if os.access(tools.parent, os.W_OK) else tools
        aside = parent / f"{_ASIDE}{os.getpid()}"
        aside.mkdir(mode=0o700)
        try:
            yield aside
        finally:
            shutil.rmtree(aside, ignore_errors=True)

    def _launchers(self) -> Path:
        """The folder that holds this onex's launcher."""
        place = recorded_commands(self._env).get("onex")
        return place.parent if place else self._home / ".local" / "bin"

    def _prepare(
        self,
        command: list[str],
        plan: ModelOnexUpdatePlan,
        aside: Path,
        report: _Report,
        stop: threading.Event | None,
    ) -> None:
        """Run uv in ``aside`` with its lines in the log, telling each step it reports."""
        self._uv_ran = True
        with _open_log(self.log_path) as stream:
            stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            stream.write(f"onex update, {stamp}: {plan.installed} -> {plan.target}\n")
            if plan.changes:
                width = max(len(change.name) for change in plan.changes)
                stream.write("What changes:\n")
                for change in plan.changes:
                    stream.write(
                        f"  {change.name:<{width}}  {change.installed or 'new'}"
                        f" -> {change.target}\n"
                    )
            stream.write(f"Running: {shlex.join(command)}\n")
            stream.flush()
            folders = {
                "UV_TOOL_DIR": str(aside / "tools"),
                "UV_TOOL_BIN_DIR": str(aside / "bin"),
            }
            try:
                ended = self._run(
                    command,
                    stream,
                    plan,
                    stop,
                    env={**terminal_environment(), **folders},
                    meanwhile=lambda: report.step(*step_of(self._uv_lines())),
                )
            except OSError as error:
                stream.write(f"uv could not start: {type(error).__name__}: {error}\n")
                ended = 127
            stream.write(f"uv exited {ended}\n")
        made = installed_versions(aside / "tools" / PACKAGE).get(PACKAGE)
        if ended or made != plan.target:
            raise OnexUpdateRefusedError(
                say(
                    "update_install_failed_kept",
                    target=plan.target,
                    now=plan.installed,
                ),
                detail=f"uv ended with {ended} and left onex {made} in {aside}",
            )

    def _check(
        self, new: Path, plan: ModelOnexUpdatePlan, stop: threading.Event | None
    ) -> None:
        """Load every command of the onex in ``new`` with its own Python."""
        probe = [str(new / "bin" / "python"), "-P", "-c", COMMAND_LOAD_PROBE]
        with tempfile.TemporaryFile("w+", encoding="utf-8") as said:
            try:
                broken = self._run(probe, said, plan, stop)
            except OSError as error:
                broken = 127
                said.write(f"{type(error).__name__}: {error}\n")
            said.seek(0)
            lines = said.read().strip().splitlines()
        if broken:
            raise OnexUpdateRefusedError(
                say(
                    "update_new_cannot_start",
                    target=plan.target,
                    now=plan.installed,
                ),
                detail=f"{(lines or ['its commands cannot load'])[-1][:300]}",
            )

    @staticmethod
    def _run(
        command: list[str],
        output: IO[str],
        plan: ModelOnexUpdatePlan,
        stop: threading.Event | None,
        *,
        env: dict[str, str] | None = None,
        meanwhile: Callable[[], None] = lambda: None,
    ) -> int:
        """Run a program to its end, or end it when the update is stopped."""
        running = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            env=env,
        )
        try:
            while running.poll() is None:
                if stop is not None and stop.is_set():
                    raise OnexUpdateRefusedError(
                        say("update_stopped", now=plan.installed)
                    )
                meanwhile()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    running.wait(timeout=_LOOK_SECONDS)
        finally:
            if running.poll() is None:
                running.terminate()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    running.wait(timeout=_END_SECONDS)
                running.kill()  # does nothing to a program that has ended
                running.wait()
        return running.returncode

    def _uv_lines(self) -> str:
        """What uv has written to the log so far."""
        if not os.access(self.log_path, os.W_OK):  # then it is not written there
            return "?"
        try:
            text = self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        lines = _COLOUR.sub("", text.partition("\nRunning: ")[2])
        return lines.partition("\n")[2]

    def repair_delegation(self) -> dict[str, object] | None:
        """Repair an older delegation setup with the installed onex's own "on".

        Its status says whether a repair is needed. Returns what "on" answered,
        or None when nothing was run.
        """
        status = self._delegation("status", "--json")
        if status is None or status.get("repair") != "needed":
            return None
        switches = status.get("switches")
        paused = isinstance(switches, dict) and switches.get("prompts") == "paused"
        argv = ("on", "--json", *(("--no-prompts",) if paused else ()))
        return self._delegation(*argv) or {}

    def _delegation(self, *argv: str) -> dict[str, object] | None:
        """The last JSON object of one ``onex delegation`` run, if it gave one."""
        try:
            completed = subprocess.run(
                [str(self._env / "bin" / "onex"), "delegation", *argv],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=600,
                env={**os.environ, "ONEX_CLI_SHOW_ALL_COMMANDS": "1"},
                check=False,
            )
            document = json.loads(completed.stdout.strip().splitlines()[-1])
        except (OSError, subprocess.TimeoutExpired, IndexError, ValueError):
            return None
        return document if isinstance(document, dict) else None

    def _not_ours(self) -> str:
        return say("update_not_ours", line=INSTALL_LINE)

    def _requirements(self) -> list[dict[str, object]]:
        """What uv records this tool environment was installed from."""
        try:
            return tool_requirements(self._env, self._not_ours())
        except ModelOnexError as error:
            raise OnexUpdateRefusedError(self._not_ours()) from error

    def _added_requirements(self) -> list[str]:
        """Packages a person added to the tool, which a reinstall must carry."""
        added = []
        for item in self._requirements():
            name = str(item["name"])
            if canonicalize_name(name) == PACKAGE:
                continue
            if set(item) - _CARRIED_KEYS:
                raise OnexUpdateRefusedError(
                    say("update_added_package_unsupported", package=name)
                )
            extras = item.get("extras")
            suffix = f"[{','.join(extras)}]" if isinstance(extras, list) else ""
            added.append(f"{name}{suffix}{item.get('specifier', '')}")
        return added

    def _installed_versions(self) -> dict[str, str]:
        return installed_versions(self._env)

    def _now(self) -> str | None:
        """The version that is installed at this moment."""
        return self._installed_versions().get(PACKAGE)

    def _get(self, url: str) -> dict[str, object]:
        try:
            response = httpx.get(url, timeout=20, follow_redirects=True)
        except ImportError as error:  # httpx lacks what this proxy needs
            raise OnexUpdateRefusedError(
                say("update_socks_proxy", line=INSTALL_LINE)
            ) from error
        response.raise_for_status()
        info = response.json()["info"]
        if not isinstance(info, dict):
            raise ValueError("the index answer has no info object")
        return info

    def _latest(self, base: str) -> str:
        try:
            return str(self._get(f"{base}/json")["version"])
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
            raise OnexUpdateRefusedError(
                say("update_latest_unread"), detail=f"{base}/json: {error!r}"
            ) from error

    def _pins(self, base: str, target: str) -> dict[str, str]:
        """The exact pins the target release declares."""
        url = f"{base}/{target}/json"
        try:
            declared = self._get(url).get("requires_dist") or []
            if not isinstance(declared, list):
                raise ValueError("requires_dist is not a list")
            requirements = [Requirement(str(item)) for item in declared]
        except (httpx.HTTPError, ValueError, KeyError, InvalidRequirement) as error:
            raise OnexUpdateRefusedError(
                say("update_target_unread", target=target), detail=f"{url}: {error!r}"
            ) from error
        return {
            canonicalize_name(requirement.name): specifier.version
            for requirement in requirements
            if requirement.marker is None
            for specifier in requirement.specifier
            if specifier.operator == "=="
        }

    def _uv(self) -> str:
        found = shutil.which("uv")
        if found and self._recent_enough(found):
            return found
        for data in self._data_homes():
            private = data / "omninode" / "uv" / "uv"
            if private.is_file() and os.access(private, os.X_OK):
                return str(private)
        raise OnexUpdateRefusedError(
            say(
                "update_uv_too_old" if found else "update_uv_missing",
                minimum=UV_MIN_VERSION,
                line=INSTALL_LINE,
            )
        )

    @staticmethod
    def _recent_enough(uv: str) -> bool:
        """Whether this uv is one the installer would use itself."""
        try:
            completed = subprocess.run(
                [uv, "--version"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            return Version(completed.stdout.split()[1]) >= Version(UV_MIN_VERSION)
        except (OSError, subprocess.TimeoutExpired, IndexError, InvalidVersion):
            return False

    def _data_homes(self) -> list[Path]:
        return uv_data_homes(self._env, self._home)

    def _dashboard_running(self) -> bool:
        return dashboard_running(self._home)

    @staticmethod
    def _succeeds(command: list[str]) -> bool:
        try:
            completed = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=240,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return completed.returncode == 0
