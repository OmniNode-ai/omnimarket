# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Remove the installer's onex from this computer (OMN-25070 AC34).

The plan only reads files, so a dry run, a refusal or a "no" changes nothing
and runs nothing. Removal goes in this order: Claude Code delegation off (it
would otherwise send every prompt to an onex that is gone), the dashboard onex
started, the sign-out (only with --all), onex itself through uv, the uv the
installer added, the PATH lines the installer wrote, what it added to a shell
for Tab, its record, and with --all ~/.onex. What the installer did not write
is never touched: a uv on PATH, a PATH line a person wrote, an onex installed
another way.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

from omnibase_core.errors.model_onex_error import ModelOnexError

from omnimarket.handlers.adapter_terminal_environment import terminal_environment
from omnimarket.handlers.added_completion import added_completion
from omnimarket.models.install_address import INSTALL_LINE
from omnimarket.nodes.node_onex_uninstall_effect.models.model_onex_uninstall import (
    EnumOnexUninstallStep,
    ModelOnexUninstallItem,
    ModelOnexUninstallPlan,
    ModelOnexUninstallRequest,
    ModelOnexUninstallResult,
)
from omnimarket.nodes.node_onex_update_effect.handlers.handler_onex_update import (
    LOG_NAME,
    PACKAGE,
    dashboard_running,
    installed_versions,
    tool_requirements,
    uv_data_homes,
    uv_tool_dirs,
)

#: The installer's address, printed after an uninstall; equal to install_url in
#: packages/omninode-onex/installer.json (a test holds them together).
#: The lines around the PATH line the installer writes (its template).
PATH_START = "# >>> onex installer >>>"
PATH_END = "# <<< onex installer <<<"
#: The same for the line that lets Tab finish onex's commands (OMN-26620 AC235).
TAB_START = "# >>> onex completion >>>"
TAB_END = "# <<< onex completion <<<"
#: The installer's record of what it added, in ~/.onex.
RECEIPT_NAME = "install-receipt.json"
#: The settings item says it goes only with --all, as the mock-up does.
ONLY_WITH_ALL = "(only with --all)"

DELEGATION_STILL_ON = (
    "Claude Code delegation is still on and onex could not switch it off."
    " Nothing was removed.\n"
    "Open Claude Code, run /plugin and turn the onex plugin off,"
    " then run onex uninstall again."
)


#: The onex plugin's names in Claude Code: today's, and the older name an earlier
#: install used (onex-delegation@onex-delegation-local).
_PLUGIN_NAMES = ("onex", "onex-delegation")


class HandlerOnexUninstall:
    """Handler for ``node_onex_uninstall_effect``."""

    def __init__(
        self, *, tool_env: Path | None = None, home: Path | None = None
    ) -> None:
        self._env = tool_env or Path(sys.prefix)
        self._home = home or Path.home()

    def handle(self, request: ModelOnexUninstallRequest) -> ModelOnexUninstallResult:
        plan = self.plan(request)
        if request.dry_run:
            return ModelOnexUninstallResult(plan=plan)
        return self.apply(request, plan)

    @property
    def log_path(self) -> Path:
        return self._home / ".onex" / LOG_NAME

    def plan(self, request: ModelOnexUninstallRequest) -> ModelOnexUninstallPlan:
        """What would go, read from files only: nothing is run or changed."""
        tool_requirements(self._env, self._not_ours())
        version = installed_versions(self._env).get(PACKAGE)
        if version is None:
            raise ModelOnexError(self._not_ours())
        items: list[ModelOnexUninstallItem] = []

        def add(step: EnumOnexUninstallStep, what: str, where: str) -> None:
            items.append(ModelOnexUninstallItem(step=step, what=what, where=where))

        if self._delegation_on():
            add(
                EnumOnexUninstallStep.DELEGATION,
                "Claude Code delegation",
                "switched off",
            )
        if dashboard_running(self._home):
            add(EnumOnexUninstallStep.DASHBOARD, "onex dashboard", "stopped")
        add(EnumOnexUninstallStep.ONEX, f"onex {version}", self._shown(self._env))
        added_uv = self._added_uv()
        if added_uv is not None:
            add(
                EnumOnexUninstallStep.UV,
                "uv (added by onex)",
                self._shown(added_uv.parent),
            )
        path_file = self._path_file()
        if path_file is not None:
            add(EnumOnexUninstallStep.PATH_LINE, "PATH line", self._shown(path_file))
        for place in self._tab_places():
            tab = "Tab for onex commands"
            add(EnumOnexUninstallStep.COMPLETION, tab, self._shown(place))
        if request.remove_settings:
            add(
                EnumOnexUninstallStep.SETTINGS,
                "settings and login",
                f"{self._shown(self._home / '.onex')}  {ONLY_WITH_ALL}",
            )
        return ModelOnexUninstallPlan(version=version, items=tuple(items))

    def apply(
        self,
        request: ModelOnexUninstallRequest,
        plan: ModelOnexUninstallPlan,
        progress: Callable[[int], None] | None = None,
    ) -> ModelOnexUninstallResult:
        """Remove what the plan lists, in its order; ``progress`` only grows."""
        report = progress or (lambda _percent: None)
        steps = {item.step for item in plan.items}
        uv = self._uv()  # found before anything changes; it runs nothing
        report(0)
        warnings: list[str] = []
        with self._log() as log:
            log.write(f"onex uninstall, {datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}\n")
            if EnumOnexUninstallStep.DELEGATION in steps:
                code = self._onex(log, "delegation", "off", "--json")
                if code != 0 or self._delegation_on():
                    raise ModelOnexError(DELEGATION_STILL_ON)
            report(10)
            if EnumOnexUninstallStep.DASHBOARD in steps and self._onex(
                log, "dashboard", "stop"
            ):
                warnings.append(
                    "Your dashboard could not be stopped. It stops when this computer restarts."
                )
            report(20)
            if request.remove_settings and self._onex(log, "logout"):
                warnings.append(
                    "onex could not sign you out; your sign-in was removed."
                )
            report(30)
            code = self._run(
                log,
                [uv, "tool", "uninstall", PACKAGE],
                {**os.environ, **uv_tool_dirs(self._env)},
            )
            if code != 0 or self._env.exists():
                raise ModelOnexError(
                    f"uv could not remove onex {plan.version}, so onex is still installed."
                    f"\nDetails: ~/.onex/{LOG_NAME}"
                )
            report(80)
            if EnumOnexUninstallStep.UV in steps:
                self._remove_added_uv(log)
            report(85)
            path_file = self._path_file()
            if path_file is not None:
                self._remove_lines(path_file, PATH_START, PATH_END)
                log.write(f"Removed the PATH lines from {path_file}\n")
            for place in self._tab_places():
                if place in self._startup_files():
                    self._remove_lines(place, TAB_START, TAB_END)
                log.write(f"Removed Tab for onex commands from {place}\n")
            for file in self._completion().values():
                file.unlink(missing_ok=True)
            report(90)
            (self._home / ".onex" / RECEIPT_NAME).unlink(missing_ok=True)
            report(95)
        if request.remove_settings:
            self._remove_settings()
        report(100)
        return ModelOnexUninstallResult(
            plan=plan, removed=True, warnings=tuple(warnings)
        )

    def _not_ours(self) -> str:
        return (
            "This onex was not installed by the onex installer, so onex uninstall"
            " leaves it as it is. Remove it the way you installed it."
        )

    def _shown(self, path: Path) -> str:
        """A path as a person reads it: ~/ for the home folder."""
        try:
            return f"~/{path.relative_to(self._home)}"
        except ValueError:
            return str(path)

    def _receipt(self) -> dict[str, object]:
        try:
            data = json.loads(
                (self._home / ".onex" / RECEIPT_NAME).read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _added_uv(self) -> Path | None:
        """The private uv the installer's record names, at the installer's place.

        Any other uv, the person's own on PATH included, is never removed.
        """
        named = self._receipt().get("uv")
        if not isinstance(named, str) or not named:
            return None
        path = Path(named)
        if (path.name, path.parent.name, path.parent.parent.name) != (
            "uv",
            "uv",
            "omninode",
        ):
            return None
        return path if path.is_file() else None

    def _path_file(self) -> Path | None:
        """The startup file the record names, while it still holds the installer's lines."""
        named = self._receipt().get("path_file")
        if not isinstance(named, str) or not named:
            return None
        path = Path(named)
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            return None
        return path if PATH_START in lines and PATH_END in lines else None

    def _startup_files(self) -> list[Path]:
        """Where the installer may have added its line for Tab."""
        zsh = Path(terminal_environment().get("ZDOTDIR") or self._home)
        names = (".bashrc", ".bash_profile", ".profile")
        return [zsh / ".zshrc", *(self._home / name for name in names)]

    def _completion(self) -> dict[str, Path]:
        return added_completion(self._home, terminal_environment())

    def _tab_places(self) -> list[Path]:
        """The files that let Tab finish onex's commands: a startup file with the marked
        line, and the file for fish, which reads its folder by itself."""
        places = []
        for file in self._startup_files():
            with contextlib.suppress(OSError, UnicodeDecodeError):
                lines = file.read_text(encoding="utf-8").splitlines()
                if TAB_START in lines and TAB_END in lines:
                    places.append(file)
        fish = self._completion().get("fish")
        return [*places, fish] if fish else places

    def _claude_settings(self) -> Path:
        configured = os.environ.get("CLAUDE_CONFIG_DIR")
        return (
            Path(configured) if configured else self._home / ".claude"
        ) / "settings.json"

    def _delegation_on(self) -> bool:
        """Whether Claude Code has the onex plugin switched on, under its name or
        the older onex-delegation name an earlier install used."""
        try:
            settings = json.loads(self._claude_settings().read_text(encoding="utf-8"))
            plugins = settings["enabledPlugins"]
        except (OSError, ValueError, KeyError, TypeError):
            return False
        if not isinstance(plugins, dict):
            return False
        return any(
            isinstance(name, str) and name.split("@")[0] in _PLUGIN_NAMES and on is True
            for name, on in plugins.items()
        )

    def _uv(self) -> str:
        """The uv that removes onex: the record's, then PATH's, then the private one."""
        added = self._added_uv()
        if added is not None and os.access(added, os.X_OK):
            return str(added)
        found = shutil.which("uv")
        if found:
            return found
        for data in uv_data_homes(self._env, self._home):
            private = data / "omninode" / "uv" / "uv"
            if private.is_file() and os.access(private, os.X_OK):
                return str(private)
        raise ModelOnexError(
            "uv was not found, so onex could not be removed. Nothing was removed.\n"
            f"To remove onex anyway, run: {INSTALL_LINE} -s -- --uninstall"
        )

    def _log(self) -> _Log:
        return _Log(self.log_path)

    def _onex(self, log: _Log, *argv: str) -> int:
        """Run this install's own onex; its exit code (127 when it cannot start)."""
        return self._run(
            log,
            [str(self._env / "bin" / "onex"), *argv],
            {**os.environ, "ONEX_CLI_SHOW_ALL_COMMANDS": "1"},
        )

    @staticmethod
    def _run(log: _Log, command: list[str], env: dict[str, str]) -> int:
        log.write(f"Running: {' '.join(command)}\n")
        log.flush()
        try:
            completed = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=log.stream,
                stderr=subprocess.STDOUT,
                env=env,
                timeout=600,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            log.write(f"{type(error).__name__}: {error}\n")
            return 127
        log.write(f"exit {completed.returncode}\n")
        return completed.returncode

    def _remove_added_uv(self, log: _Log) -> None:
        added = self._added_uv()
        if added is None:
            return
        added.unlink(missing_ok=True)
        for folder in (added.parent, added.parent.parent):
            try:
                folder.rmdir()  # only when empty, as the installer does
            except OSError:
                break
        log.write(f"Removed the uv the installer added: {added}\n")

    @staticmethod
    def _remove_lines(path: Path, start: str, end: str) -> None:
        """Drop each block of the installer and the blank line it put before it.

        Every other line stays byte for byte; a symlinked startup file is
        written through its link, with its own permissions.
        """
        target = path.resolve()
        lines = target.read_text(encoding="utf-8").splitlines(keepends=True)
        kept: list[str] = []
        inside = False
        for line in lines:
            bare = line.rstrip("\r\n")
            if not inside and bare == start:
                inside = True
                if kept and kept[-1].strip() == "":
                    kept.pop()
                continue
            if inside:
                inside = bare != end
                continue
            kept.append(line)
        if inside:  # an unclosed block is not one the installer wrote whole
            return
        mode = target.stat().st_mode & 0o7777
        handle, temporary = tempfile.mkstemp(
            dir=target.parent, prefix=f".{target.name}."
        )
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                stream.write("".join(kept))
            Path(temporary).chmod(mode)
            Path(temporary).replace(target)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    def _remove_settings(self) -> None:
        settings = self._home / ".onex"
        if settings.is_symlink():
            settings.unlink()
        elif settings.is_dir():
            shutil.rmtree(settings)


def _open_log(path: Path) -> IO[str]:
    """The log file, or the null device when it cannot be written."""
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        return path.open("w", encoding="utf-8")
    except OSError:
        return Path(os.devnull).open("w", encoding="utf-8")


class _Log:
    """~/.onex/install.log for this run, or nowhere when it cannot be written."""

    def __init__(self, path: Path) -> None:
        self.stream = _open_log(path)

    def write(self, text: str) -> None:
        self.stream.write(text)

    def flush(self) -> None:
        self.stream.flush()

    def __enter__(self) -> _Log:
        return self

    def __exit__(self, *_: object) -> None:
        self.stream.close()
