# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Update the uv-installed customer package omninode-onex (OMN-25070).

uv prepares the new version in a folder beside the installed one. It is checked
there, by reading that environment and loading its own commands, and takes the
place of the installed one in one step: until then the installed onex works, and
an update that is stopped or fails changes nothing (OMN-26620 AC228).

A release names the files it is made of. onex loads those that differ itself and shows
the bytes that arrive, and uv puts them into a second name of the installed environment,
without any network (AC229 to AC231). Where that is not possible, uv chooses and loads
the packages as before (AC237).

The running command lives in the environment that is replaced, so everything it
needs is imported before. Settings and login live in ``~/.onex``; the only file
written there is ``install.log``, which holds uv's own lines and the package
changes, as the installer's does (OMN-25070 amendment 6, AC32).
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from email.message import Message
from importlib.metadata import distributions
from pathlib import Path
from typing import IO, Any, NamedTuple

import httpx
from omnibase_core.errors.model_onex_error import ModelOnexError
from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from omnimarket.config.service_endpoints import service_endpoint_url
from omnimarket.handlers.adapter_terminal_environment import terminal_environment
from omnimarket.handlers.added_completion import added_completion, renew_completion
from omnimarket.handlers.cli_failure import say, shown_path
from omnimarket.handlers.container.container_overlay_dependencies import (
    packaged_contract_value,
)
from omnimarket.handlers.exact_environment import (
    can_start_from,
    megabytes,
    own_settings,
    own_way_of_loading,
    record,
    room_needed,
    second_name,
    sync_command,
)
from omnimarket.handlers.exact_parts import (
    Pace,
    Part,
    PartsError,
    clear,
    in_use,
    listed,
    load,
    loaded,
    read_list,
    reason,
    this_system,
)
from omnimarket.handlers.tool_environment_swap import (
    between_tasks,
    installation_runs,
    only_installation,
    put_in_place,
    recorded_commands,
    task_is_running,
)
from omnimarket.handlers.update_record import keep, kept
from omnimarket.models.install_address import INSTALL_LINE
from omnimarket.models.onex_update import (
    EnumOnexUpdateStatus,
    ModelOnexUpdateRequest,
    ModelOnexUpdateStep,
)
from omnimarket.nodes.node_onex_update_effect.models.model_onex_update import (
    EnumOnexDashboardAfterUpdate,
    ModelOnexExactParts,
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
#: The reasons that lie between this computer and the package index.
_ON_THE_WAY = frozenset(
    {"offline", "server", "proxy", "certificate", "certificate_file", "refused"}
)
#: What deletes the old onex, and goes on when the update has ended.
_DELETE = '/bin/rm -rf -- "$1" &'
_BOUNDS = packaged_contract_value(
    "omnimarket.nodes.node_onex_update_effect", "update_bounds"
)
#: What a stopped program gets to end by itself before it is ended by force.
_END_SECONDS: float = _BOUNDS["end_seconds"]
#: After this many seconds an update says why it takes so long, once.
_LONG_SECONDS: float = _BOUNDS["explain_after_seconds"]
#: How long a running program is waited for before a stop is looked at again.
_LOOK_SECONDS: float = _BOUNDS["look_every_seconds"]
#: How long an update that has everything waits for another installation to end.
_OTHER_SECONDS: float = _BOUNDS["wait_for_another_seconds"]
#: What the steps after the last byte take, as the time left counts them.
_FINISH_SECONDS: float = _BOUNDS["finish_seconds"]
#: How long the new onex may take to write what a shell knows of its commands.
_COMPLETION_SECONDS: float = _BOUNDS["completion_seconds"]
#: The most bytes a second while a new version is loaded ahead.
_QUIET_SPEED: float = _BOUNDS["quiet_bytes_a_second"]
#: How long the bytes are watched for a speed, and how long at least.
_SPEED_OVER: float = _BOUNDS["speed_over_seconds"]
_SPEED_AFTER: float = _BOUNDS["speed_after_seconds"]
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
    generic sentence and logs the text. ``command`` is for an onex that was installed another
    way (AC237): what updates it, or "" where trying again changes nothing.
    """

    def __init__(
        self, message: str, *, detail: str = "", command: str | None = None
    ) -> None:
        super().__init__(message)
        self.detail = detail
        self.command = command


class _TakenBackError(Exception):
    """The word to take the place was taken back while the update waited for a task."""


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
        self._pace = Pace(_SPEED_OVER, _SPEED_AFTER)
        self._explained = False

    def step(self, percent: int, doing: str, *, ready: bool = False) -> None:
        seconds = int(time.monotonic() - self._started)
        if self._last == (percent, doing, seconds):
            return
        self._last = percent, doing, seconds
        note = self._why(doing, seconds)
        self._tell(
            ModelOnexUpdateStep(
                percent=percent, doing=doing, seconds=seconds, note=note, ready=ready
            )
        )

    def loading(self, there: int, everything: int) -> None:
        """The files that arrive, by their bytes (OMN-26620 AC231)."""
        self._pace.told(there)
        seconds = int(time.monotonic() - self._started)
        doing = say("update_step_downloading")
        left = self._pace.left(everything - there)
        self._tell(
            ModelOnexUpdateStep(
                percent=1 + int(93 * there / everything) if everything else 94,
                doing=doing,
                seconds=seconds,
                note=self._why(doing, seconds),
                there=there,
                everything=everything,
                speed=self._pace.speed,
                left=None if left is None else left + _FINISH_SECONDS,
            )
        )

    def _why(self, doing: str, seconds: int) -> str:
        """Once, after a minute: why it takes so long, and that onex works meanwhile."""
        if seconds < _LONG_SECONDS or self._explained:
            return ""
        if doing == say("update_step_reading"):
            note = say("update_slow_list")
        elif doing.startswith(say("update_step_downloading")):
            note = say("update_slow_download")
        else:
            return ""
        self._explained = True
        return note + "\n" + say("update_keeps_working", now=self._installed)


def _why(error: Exception, url: str) -> str:
    """The word for why the address did not answer, as for the files of onex."""
    if isinstance(error, httpx.HTTPStatusError):
        code = error.response.status_code
        return reason(urllib.error.HTTPError(url, code, "", Message(), None), url)
    if not isinstance(
        error, httpx.TransportError
    ):  # the address, or the proxy's, is none
        return reason(ValueError(), url)
    seen: BaseException | None = error
    while seen and not isinstance(seen, ssl.SSLCertVerificationError):
        seen = seen.__cause__ or seen.__context__
    return reason(urllib.error.URLError(seen or error), url)


def _another_way(tool: str, command: str) -> OnexUpdateRefusedError:
    return OnexUpdateRefusedError(
        say("update_another_way", tool=tool, line=command), command=command
    )


def _released(release: dict[str, Any]) -> datetime | None:
    """When the package index got this release."""
    try:
        return datetime.fromisoformat(release["urls"][0]["upload_time_iso_8601"])
    except (LookupError, TypeError, ValueError):
        return None


class _Compared(NamedTuple):
    """The installed onex against the target."""

    versions: dict[str, str]
    installed: str
    target: str
    status: EnumOnexUpdateStatus
    #: The page of onex in the package index.
    base: str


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

    def newer(self, request: ModelOnexUpdateRequest) -> str:
        """The target when it is newer than the installed onex, else nothing. One page of
        the package index is read for it, and no file is loaded (OMN-26620 AC234)."""
        found = self._compare(request)
        return found.target if found.status is EnumOnexUpdateStatus.UPDATE else ""

    def _compare(self, request: ModelOnexUpdateRequest) -> _Compared:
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
                say("update_not_a_release", now=installed),
                detail=f"{target!r}: {error}",
            ) from error
        target = str(new)  # v1.0.1 and 1.0.1 are one release, installed as one
        if new == old:
            status = EnumOnexUpdateStatus.CURRENT
        elif new < old:
            status = EnumOnexUpdateStatus.AHEAD
        else:
            status = EnumOnexUpdateStatus.UPDATE
        return _Compared(versions, installed, target, status, base)

    def plan(self, request: ModelOnexUpdateRequest) -> ModelOnexUpdatePlan:
        """The installed version against the target. Changes nothing."""
        versions, installed, target, status, base = self._compare(request)
        changes: tuple[ModelOnexPinChange, ...] = ()
        exact, released, here, takes = None, None, 0, None
        if status is EnumOnexUpdateStatus.UPDATE:
            release = self._release(base, target)
            exact = self._exact(release, target, versions, request)
            released = _released(release)
            if exact:
                here = loaded(exact.missing, self.parts_folder)
                takes = self._takes(exact.size - here)
            pins = {PACKAGE: target, **self._pins(release, target)}
            changes = tuple(
                ModelOnexPinChange(
                    name=name, installed=versions.get(name), target=version
                )
                for name, version in pins.items()
                if versions.get(name) != version
            )
        return ModelOnexUpdatePlan(
            status=status,
            installed=installed,
            target=target,
            changes=changes,
            exact=exact,
            released=released,
            here=here,
            takes=takes,
        )

    def _takes(self, rest: int) -> float | None:
        """How long an update takes that still has to load so many bytes."""
        speed = kept(self._home / ".onex").get("speed")
        if not rest:
            return _FINISH_SECONDS
        if not isinstance(speed, int | float) or speed <= 0:
            return None
        return rest / speed + _FINISH_SECONDS

    @property
    def launcher(self) -> Path:
        """The file that starts this onex."""
        return self._launchers() / "onex"

    def comes_first(self) -> Path | None:
        """Another onex that a terminal starts when onex is typed (OMN-26620 AC236)."""
        first = shutil.which("onex")
        own = (self._env / "bin").resolve()
        if first is None or Path(first).resolve().parent == own:
            return None
        return Path(os.path.abspath(first))

    def _look_first(self, now: str) -> None:
        """Say what would stop an update later, before anything is loaded (AC236)."""
        if (
            terminal_environment().get("SUDO_USER")
            and self._env.stat().st_uid != os.geteuid()  # else it is root's own onex
        ):
            raise OnexUpdateRefusedError(say("update_sudo", now=now))
        tools, own = self._env.parent, (self._env / "bin").resolve()
        places = [tools, self._env]
        if (tools / ".lock").exists():
            places.append(tools / ".lock")
        for command in recorded_commands(self._env).values():
            if not os.path.lexists(command):  # an update puts it there again
                places.append(next(x for x in command.parents if x.exists()))
            elif command.resolve().parent != own:
                raise OnexUpdateRefusedError(
                    say("update_launcher_taken", path=command, now=now)
                )
        for place in places:
            if not os.access(place, os.W_OK):
                raise OnexUpdateRefusedError(
                    say("update_cannot_write", folder=place, now=now)
                )

    def task_runs(self) -> bool:
        """Whether a task runs with this onex now, also in another window."""
        return task_is_running(self._env)

    def load_ahead(
        self, plan: ModelOnexUpdatePlan, stop: threading.Event | None = None
    ) -> None:
        """Load the files of a new version slowly, for an update later on (AC234). Nothing
        else is changed, and nothing is loaded where uv has to choose the files."""
        if plan.exact:
            self._look_first(plan.installed)
            self._load(
                plan, plan.exact, _Report(plan.installed, None), stop, ahead=True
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
        go: threading.Event | None = None,
    ) -> ModelOnexUpdateResult:
        """Prepare the planned target aside, check it, and put it in place.

        ``progress`` is told each step with the time it has taken; 100 comes only when
        everything is done. ``stop`` ends the update from another thread, as Ctrl-C
        does from the terminal: the installed onex stays, and nothing else is left but
        the files that have arrived, for the next try. With ``go``, the new onex waits
        beside the installed one until it is set, and says so with a step that is
        ``ready``. Cleared again while a task still runs, it waits again.
        """
        now = self._now()  # another update may have ended while the question waited
        plan = plan.model_copy(update={"installed": now or plan.installed})
        self._look_first(plan.installed)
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
        tools = self._env.parent

        def look() -> None:
            self._go_on(plan, stop)

        def wait_for_tasks() -> None:
            look()
            if go is not None and not go.is_set():
                raise _TakenBackError
            report.step(98, say("update_step_waiting"))
            time.sleep(_LOOK_SECONDS)

        if plan.exact:
            self._load(plan, plan.exact, report, stop)
        wait = _OTHER_SECONDS if plan.exact else 0
        try:
            with self._aside() as aside:
                new = aside / "tools" / PACKAGE
                with only_installation(tools, wait, look):
                    there = plan.exact is not None and self._is_there(plan)
                    if plan.exact is None:
                        self._prepare(command, plan, aside, report, stop)
                    elif not there:
                        self._put_together(
                            command, plan, plan.exact, aside, report, stop
                        )
                if not there:  # else another update has just put it there
                    self._check(new, plan, report, stop)
                    placed = False
                    while not placed:
                        self._wait_for(go, report, look)
                        with (
                            contextlib.suppress(_TakenBackError),
                            between_tasks(
                                self._env, _OTHER_SECONDS, look, wait_for_tasks
                            ),
                        ):
                            look()
                            if not self._is_there(plan):
                                put_in_place(new, self._env, self._launchers())
                            placed = True
                    self._delete_behind(aside)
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
        report.step(99, say("update_step_checking"))
        clear(self.parts_folder)
        added = added_completion(self._home, terminal_environment())
        renew_completion(Path(onex), added, _COMPLETION_SECONDS)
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

    @staticmethod
    def _delete_behind(aside: Path) -> None:
        """Have the old onex deleted without waiting for it: a Mac needs eight seconds for its
        files. It is renamed first, so that no other update meets it half there. What a
        shutdown leaves of it goes with the next update."""
        old = aside.with_name(f"{aside.name}.old")
        with contextlib.suppress(OSError):
            aside.rename(old)
            subprocess.run(
                ["/bin/sh", "-c", _DELETE, "sh", str(old)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                check=False,
            )

    @staticmethod
    def _wait_for(
        go: threading.Event | None, report: _Report, look: Callable[[], None]
    ) -> None:
        """Say that the new onex is ready, and return once it may take its place."""
        while go is not None and not go.is_set():
            look()
            report.step(98, say("update_step_ready"), ready=True)
            go.wait(_LOOK_SECONDS)

    def stopped(self, plan: ModelOnexUpdatePlan) -> str:
        """What to say after an update was stopped: which onex is installed now."""
        now = self._now()
        if now == plan.target:
            return say("update_stopped_late", now=now)
        return say("update_stopped", now=now)

    def remove_leftovers(self, *, loaded: bool = False) -> None:
        """Remove what updates and installs left beside the tools that were killed. With
        loaded also the files that wait for an update: there is no newer onex for them."""
        if loaded:
            clear(self.parts_folder)
        tools = self._env.parent
        for left in (*tools.parent.glob(f"{_ASIDE}*"), *tools.glob(f"{_ASIDE}*")):
            owner = left.name.removeprefix(_ASIDE).removesuffix(".new")
            owner = owner.removesuffix(".old")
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

    @property
    def parts_folder(self) -> Path:
        """Where the files of a new onex wait until they are installed: an update that
        was stopped goes on with them (OMN-26620 AC230)."""
        return self._home / ".onex" / "parts"

    @staticmethod
    def _go_on(plan: ModelOnexUpdatePlan, stop: threading.Event | None) -> None:
        if stop is not None and stop.is_set():
            raise OnexUpdateRefusedError(say("update_stopped", now=plan.installed))

    def _is_there(self, plan: ModelOnexUpdatePlan) -> bool:
        """Whether another update or install has put the target, or a newer onex, in place."""
        now = self._now()
        return now is not None and Version(now) >= Version(plan.target)

    def _load(
        self,
        plan: ModelOnexUpdatePlan,
        exact: ModelOnexExactParts,
        report: _Report,
        stop: threading.Event | None,
        *,
        ahead: bool = False,
    ) -> None:
        """Have the files that differ, and no others. Ahead of an update they come slowly,
        and their speed says nothing about the connection."""
        clear(self.parts_folder, exact.parts)  # of a version that is no longer wanted
        self._have_room(plan, exact)
        slowly: dict[str, Any] = {"together": 1, "speed": _QUIET_SPEED} if ahead else {}
        rest = exact.size - loaded(exact.missing, self.parts_folder)
        if rest and not ahead and installation_runs(self._env.parent):
            # With nothing left to load it is waited for: often it is this same update.
            raise OnexUpdateRefusedError(say("update_another_runs", now=plan.installed))
        began = time.monotonic()
        with self._in_words(plan, stop):
            load(
                exact.missing,
                self.parts_folder,
                report.loading,
                opener=urllib.request.urlopen,
                stop=stop,
                **slowly,
            )
        took = time.monotonic() - began
        if rest and took >= _SPEED_AFTER and not ahead:
            keep(self._home / ".onex", speed=rest / took)

    @contextlib.contextmanager
    def _in_words(
        self, plan: ModelOnexUpdatePlan, stop: threading.Event | None
    ) -> Iterator[None]:
        """Say in a sentence why the files could not be had."""
        try:
            yield
        except PartsError as error:
            self._go_on(plan, stop)
            raise OnexUpdateRefusedError(
                say(
                    f"update_load_{error.kind}",
                    now=plan.installed,
                    target=plan.target,
                    folder=shown_path(self.parts_folder),
                ),
                detail=str(error.detail),
            ) from error

    def _have_room(self, plan: ModelOnexUpdatePlan, exact: ModelOnexExactParts) -> None:
        """Refuse before anything is loaded when the disk is too full (OMN-26620 AC236)."""
        for folder, needed in room_needed(exact.missing, self._env, self.parts_folder):
            free = shutil.disk_usage(folder).free
            if free < needed:
                raise OnexUpdateRefusedError(
                    say(
                        "update_no_room",
                        needed=megabytes(needed),
                        free=megabytes(free),
                        now=plan.installed,
                    )
                )

    def _put_together(
        self,
        command: list[str],
        plan: ModelOnexUpdatePlan,
        exact: ModelOnexExactParts,
        aside: Path,
        report: _Report,
        stop: threading.Event | None,
    ) -> None:
        """Make the new environment from the loaded files, without any network."""

        def look() -> None:
            self._go_on(plan, stop)
            report.step(95, say("update_step_installing"))

        look()
        new = aside / "tools" / PACKAGE
        uv = command[0]
        if exact.from_installed:
            second_name(self._env, new, look)
            command = sync_command(uv, new, self.parts_folder, exact.parts)
        else:
            self._have_python(uv, plan, stop)
            folder = ("--find-links", str(self.parts_folder))
            command = [*command, "--no-config", "--offline", "--no-index", *folder]
        env = own_settings(terminal_environment(), aside)
        with self._in_words(plan, stop), in_use(self.parts_folder):
            self._prepare(command, plan, aside, report, stop, env=env)
        if exact.from_installed:
            record(new, self._env, PACKAGE, plan.target, PYTHON)

    def _have_python(
        self, uv: str, plan: ModelOnexUpdatePlan, stop: threading.Event | None
    ) -> None:
        """Let uv bring the Python that onex runs on, when this computer has none."""
        with tempfile.TemporaryFile("w+", encoding="utf-8") as said:
            if self._run([uv, "python", "find", PYTHON], said, plan, stop):
                self._run([uv, "python", "install", PYTHON], said, plan, stop)

    def _prepare(
        self,
        command: list[str],
        plan: ModelOnexUpdatePlan,
        aside: Path,
        report: _Report,
        stop: threading.Event | None,
        *,
        env: dict[str, str] | None = None,
    ) -> None:
        """Run uv in ``aside`` with its lines in the log, telling each step it reports;
        with an ``env`` of its own it only puts together what has been loaded."""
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
                    env={**(env or terminal_environment()), **folders},
                    meanwhile=lambda: report.step(
                        *(
                            (96, say("update_step_installing"))
                            if env
                            else step_of(self._uv_lines())
                        )
                    ),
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
        self,
        new: Path,
        plan: ModelOnexUpdatePlan,
        report: _Report,
        stop: threading.Event | None,
    ) -> None:
        """Load every command of the onex in ``new`` with its own Python. A Mac looks at
        every new file then, and the time goes on meanwhile."""

        def meanwhile() -> None:
            report.step(97, say("update_step_checking"))

        meanwhile()
        probe = [str(new / "bin" / "python"), "-P", "-c", COMMAND_LOAD_PROBE]
        with tempfile.TemporaryFile("w+", encoding="utf-8") as said:
            try:
                broken = self._run(probe, said, plan, stop, meanwhile=meanwhile)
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
                HandlerOnexUpdate._go_on(plan, stop)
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
            raise self._installed_another_way() from error

    def _installed_another_way(self) -> OnexUpdateRefusedError:
        """Who installed this onex, and the command that updates it (AC237). Its own files
        say it: each installer leaves its name with a package."""
        env = self._env
        if (env / "pipx_metadata.json").is_file():
            return _another_way("pipx", f"pipx upgrade {PACKAGE}")
        about = next(
            env.glob("lib/python*/site-packages/omninode_onex-*.dist-info"), env
        )
        try:
            source = json.loads((about / "direct_url.json").read_text(encoding="utf-8"))
            if source["dir_info"]["editable"]:
                place = source["url"].removeprefix("file://")
                return OnexUpdateRefusedError(
                    say("update_a_copy", folder=place), command=""
                )
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass  # no such file, or none of a developer copy: the installer's name decides
        try:
            installer = (about / "INSTALLER").read_text(encoding="utf-8").strip()
        except OSError:
            installer = ""
        if installer == "pip":
            first = shutil.which("pip")
            mine = first is not None and Path(first).parent == env / "bin"
            pip = "pip" if mine else f"{env}/bin/python -m pip"
            return _another_way("pip", f"{pip} install --upgrade {PACKAGE}")
        if installer == "uv":
            return _another_way(
                "uv pip", f"uv pip install --python {env} --upgrade {PACKAGE}"
            )
        return OnexUpdateRefusedError(self._not_ours(), command="")

    def _added_requirements(self) -> list[str]:
        """Packages a person added to the tool, which a reinstall must carry."""
        added = []
        for item in self._requirements():
            name = str(item["name"])
            if canonicalize_name(name) == PACKAGE:
                continue
            if set(item) - _CARRIED_KEYS:
                raise OnexUpdateRefusedError(
                    say(
                        "update_added_package_unsupported",
                        package=name,
                        now=self._now(),
                    )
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

    def _get(self, url: str) -> bytes:
        """What the address answers, or a ``PartsError`` with the reason why it does not."""
        try:
            response = httpx.get(url, timeout=20, follow_redirects=True)
            response.raise_for_status()
        except ImportError as error:  # httpx lacks what this proxy needs
            raise OnexUpdateRefusedError(
                say("update_socks_proxy", now=self._now(), line=INSTALL_LINE)
            ) from error
        except (httpx.HTTPError, httpx.InvalidURL, ValueError) as error:
            raise PartsError(_why(error, url), f"{url}: {error!r}") from error
        except OSError as error:  # the file with the certificates cannot be read
            raise PartsError("certificate_file", repr(error)) from error
        return response.content

    def _page(self, url: str) -> dict[str, Any]:
        """What the package index says about onex, or about one version of it."""
        page = json.loads(self._get(url))
        if not isinstance(page["info"], dict):
            raise ValueError("the index answer has no info object")
        return dict(page)

    def _latest(self, base: str) -> str:
        try:
            return str(self._page(f"{base}/json")["info"]["version"])
        except (PartsError, ValueError, KeyError, TypeError) as error:
            raise self._unread(error, "update_latest_unread") from error

    def _unread(
        self, error: Exception, otherwise: str, **names: object
    ) -> OnexUpdateRefusedError:
        """Why the package index could not be read, when the way to it was the trouble, and
        ``otherwise`` when it was what the index said."""
        now, detail = self._now(), repr(error)
        if isinstance(error, PartsError) and error.kind in _ON_THE_WAY:
            return OnexUpdateRefusedError(
                say(f"update_page_{error.kind}", now=now), detail=detail
            )
        return OnexUpdateRefusedError(say(otherwise, now=now, **names), detail=detail)

    def _release(self, base: str, target: str) -> dict[str, Any]:
        """What the package index says about the target."""
        try:
            return self._page(f"{base}/{target}/json")
        except (PartsError, ValueError, KeyError, TypeError) as error:
            raise self._unread(error, "update_target_unread", target=target) from error

    def _exact(
        self,
        release: dict[str, Any],
        target: str,
        installed: dict[str, str],
        request: ModelOnexUpdateRequest,
    ) -> ModelOnexExactParts | None:
        """The files the target is made of. None where uv has to choose them: the release
        names none for this computer, a person added packages, or uv is told to load from
        a place of its own (OMN-26620 AC237)."""
        try:
            wheels = [
                file
                for file in release.get("urls") or []
                if file["packagetype"] == "bdist_wheel"
            ]
            if wheels and all(file.get("yanked") for file in wheels):
                raise OnexUpdateRefusedError(
                    say("update_withdrawn", target=target, now=self._now())
                )
            if (
                not wheels
                or request.find_links
                or len(self._requirements()) > 1
                or own_way_of_loading(terminal_environment(), self._home)
            ):
                return None
            own = wheels[0]
            content = self._get(own["url"])
            digest = own["digests"]["sha256"]
            if hashlib.sha256(content).hexdigest() != digest:
                raise ValueError("the package of onex arrived damaged")
            told = read_list(io.BytesIO(content))
            found = listed(told, this_system()) if told else None
            itself = Part(PACKAGE, target, own["url"], len(content), digest)
        except (
            zipfile.BadZipFile,
            PartsError,
            ValueError,
            KeyError,
            TypeError,
        ) as error:
            raise self._unread(error, "update_target_unread", target=target) from error
        if found is None or found.python != PYTHON:
            return None
        parts = (itself, *found.parts)
        start = can_start_from(self._env, PYTHON)
        have = installed if start else {}
        return ModelOnexExactParts(
            parts=parts,
            missing=tuple(
                part
                for part in parts
                if have.get(canonicalize_name(part.name)) != part.version
            ),
            from_installed=start,
            news=found.news,
        )

    def _pins(self, release: dict[str, Any], target: str) -> dict[str, str]:
        """The exact pins the target release declares."""
        try:
            declared = release["info"].get("requires_dist") or []
            if not isinstance(declared, list):
                raise ValueError("requires_dist is not a list")
            requirements = [Requirement(str(item)) for item in declared]
        except (ValueError, InvalidRequirement) as error:
            raise self._unread(error, "update_target_unread", target=target) from error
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
                now=self._now(),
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
