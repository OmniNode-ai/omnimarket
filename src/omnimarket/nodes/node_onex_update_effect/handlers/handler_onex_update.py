# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Update the uv-installed customer package omninode-onex in place (OMN-25070).

The running command lives in the tool environment it replaces, so everything it
needs is imported before the install, and the new install is checked by reading
that environment and starting its own ``onex``. Settings and login live in
``~/.onex``; the only file written there is ``install.log``, which holds uv's
own lines and the package changes, as the installer's does (OMN-25070
amendment 6, AC32).
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable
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
from omnimarket.handlers.cli_failure import say
from omnimarket.models.install_address import INSTALL_LINE
from omnimarket.models.onex_update import EnumOnexUpdateStatus, ModelOnexUpdateRequest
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
        progress: Callable[[int], None] | None = None,
    ) -> ModelOnexUpdateResult:
        """Install the planned target over the current one and check it.

        ``progress`` is told a percentage that only grows: it creeps while uv
        is quiet and reaches 100 only when everything is done.
        """
        report = progress or (lambda _percent: None)
        report(0)
        command = [self._uv(), "tool", "install", "--python", PYTHON, "--no-build"]
        if request.find_links:
            command += ["--find-links", request.find_links]
        for requirement in self._added_requirements():
            command += ["--with", requirement]
        command.append(f"{PACKAGE}=={plan.target}")
        dashboard_was_running = self._dashboard_running()
        report(5)
        returncode = self._run_logged(
            command, plan, {**os.environ, **self._uv_dirs()}, report
        )
        report(85)
        now = self._installed_versions().get(PACKAGE)
        if returncode != 0:
            if now:
                raise OnexUpdateRefusedError(
                    say(
                        "update_install_failed_kept",
                        target=plan.target,
                        now=now,
                        line=INSTALL_LINE,
                    )
                )
            raise OnexUpdateRefusedError(
                say("update_install_failed_gone", target=plan.target, line=INSTALL_LINE)
            )
        if now != plan.target:
            raise OnexUpdateRefusedError(
                say("update_installed_elsewhere", now=now, line=INSTALL_LINE),
                detail=f"this onex is {now}; the install went somewhere else than {self._env}",
            )
        onex = str(self._env / "bin" / "onex")
        broken = self._broken_command()
        if broken:
            raise OnexUpdateRefusedError(
                say("update_new_install_broken", target=plan.target, line=INSTALL_LINE),
                detail=(
                    f"onex {plan.target} was installed but {broken}. Go back with:"
                    f" {self._way_back(command, plan)}"
                ),
            )
        report(95)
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
        report(100)
        return ModelOnexUpdateResult(plan=plan, applied=True, dashboard=dashboard)

    def _run_logged(
        self,
        command: list[str],
        plan: ModelOnexUpdatePlan,
        env: dict[str, str],
        report: Callable[[int], None],
    ) -> int:
        """Run uv with its lines in the log, the percentage creeping 5 to 84.

        The steps slow as it goes (1 s, then 2, 3 and 4 s apart), so a long
        install still moves at least every 5 s, as the installer's bar does.
        """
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
            try:
                running = subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=stream,
                    stderr=subprocess.STDOUT,
                    env=env,
                )
            except OSError as error:
                stream.write(f"uv could not start: {type(error).__name__}: {error}\n")
                return 127
            percent, last = 5, time.monotonic()
            while running.poll() is None:
                time.sleep(0.2)
                share = (percent - 5) * 100 // 80
                gap = 1 if share < 25 else 2 if share < 60 else 3 if share < 85 else 4
                if time.monotonic() - last >= gap and percent < 84:
                    percent += 1
                    last = time.monotonic()
                    report(percent)
            stream.write(f"uv exited {running.returncode}\n")
            return running.returncode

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

    def _way_back(self, command: list[str], plan: ModelOnexUpdatePlan) -> str:
        """The install command for the old version, ready to paste.

        It carries the same uv, tool directories and added packages as the
        update, so going back does not make a second onex or lose a package.
        """
        back = [*command[:-1], f"{PACKAGE}=={plan.installed}"]
        dirs = " ".join(
            f"{name}={shlex.quote(value)}"
            for name, value in sorted(self._uv_dirs().items())
        )
        return f"{dirs} {shlex.join(back)}"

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

    def _uv_dirs(self) -> dict[str, str]:
        return uv_tool_dirs(self._env)

    def _installed_versions(self) -> dict[str, str]:
        return installed_versions(self._env)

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

    def _broken_command(self) -> str | None:
        """Why a command of the new install cannot load, or None when all load."""
        python = str(self._env / "bin" / "python")
        try:
            completed = subprocess.run(
                [python, "-P", "-c", COMMAND_LOAD_PROBE],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=240,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            return f"its commands could not be checked ({type(error).__name__})"
        if completed.returncode == 0:
            return None
        lines = completed.stderr.strip().splitlines()
        return lines[-1][:300] if lines else "its commands cannot load"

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
