# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The broker lag read's schedule: render, install, uninstall and run it on a declared host.

The cadence, the hosts, their scheduler and their unit environment are all the overlay's
``schedule`` block. The unit runs from the registry root and from nowhere else: a root under
``omni_worktrees`` is refused, because a worktree is removed the tick after its work merges and the
schedule would then fail silently. A Linux host gets a systemd user timer and a Mac a launchd agent.
``uninstall`` is the rollback: it stops the schedule and removes its unit files, nothing else.
"""

from __future__ import annotations

import os
import plistlib
import re
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from omnimarket.handlers.rules_unit_roots import (
    refuse_worktree_plists,
    refuse_worktree_roots,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    NODE_NAME,
    ModelLabAlarmOverlay,
    ModelLabAlarmScheduleHost,
)

NODE_MODULE = f"omnimarket.nodes.{NODE_NAME}"
OVERLAY_ROOTS_ENV = "ONEX_SKILL_OVERLAY_ROOTS"
_SAFE_PATH = re.compile(r"^[A-Za-z0-9_@+=:,./~-]+$")

#: The verb the overlay's ``schedule`` block runs; a condition's own block names its verb.
BROKER_LAG_VERB = "broker-lag"

#: What a verb's run imports after ``__main__`` has loaded: the broker clients import these at the first bus call, so an
#: interpreter whose ``omnibase_core`` or ``omnibase_infra`` lacks one passes an ``__main__`` import and fails every tick
#: (``ModuleNotFoundError: omnibase_core.enums.enum_event_bus_type``, the Mac broker-lag unit, 2026-12-01).
RUNTIME_IMPORTS: tuple[str, ...] = (
    "omnibase_core.enums.enum_event_bus_type",
    "omnibase_infra.errors",
    "omnibase_infra.cli.delegate_lane_credentials",
    "omnibase_infra.handlers.handler_node_broker_resolve",
)

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


class ModelLabAlarmScheduleResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    exit_code: int
    stdout: str = ""
    stderr: str = ""
    #: The unit file text, set only by a dry install; its stdout starts with the same text.
    rendered: str = ""


def run_command(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            list(command), capture_output=True, text=True, check=False
        )
    except FileNotFoundError as exc:
        return subprocess.CompletedProcess(list(command), 127, "", str(exc))


def _log_stem(verb: str) -> str:
    """The broker lag keeps its log names; a condition's unit logs under its verb, so two units never share a file."""
    return "lab-alarm" if verb == BROKER_LAG_VERB else f"lab-alarm-{verb}"


def _safe(path: Path, what: str) -> str:
    text = str(path)
    if not _SAFE_PATH.match(text):
        raise ValueError(
            f"{what} {text!r} holds a character a unit line cannot carry unquoted"
        )
    return text


def _assignment(name: str, value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return f'Environment="{name}={escaped}"\n'


def _unit_environment(
    host: ModelLabAlarmScheduleHost, omni_root: Path, home: Path, overlay_root: Path
) -> dict[str, str]:
    user_home = _safe(home, "home")
    root = _safe(omni_root, "registry root")
    return {
        "HOME": user_home,
        "OMNI_HOME": root,
        OVERLAY_ROOTS_ENV: _safe(overlay_root, "overlay root"),
        "PATH": f"{user_home}/.local/bin:/usr/local/bin:/usr/bin:/bin",
        **{
            name: value.replace("$OMNI_HOME", root).replace("$HOME", user_home)
            for name, value in host.environment.items()
        },
    }


def render_systemd(
    overlay: ModelLabAlarmOverlay,
    host: ModelLabAlarmScheduleHost,
    *,
    omni_root: Path,
    home: Path,
    overlay_root: Path,
    verb: str = BROKER_LAG_VERB,
) -> tuple[str, str]:
    """The systemd user service and timer text."""
    schedule = overlay.schedule
    root = _safe(omni_root, "registry root")
    python = _safe(omni_root / host.venv / "bin" / "python", "venv interpreter")
    state = _safe(omni_root / schedule.state_directory, "state directory")
    environment = _unit_environment(host, omni_root, home, overlay_root)
    service = (
        "# Rendered by the lab alarm node (schedule install); the overlay owns the cadence,\n"
        "# so change the overlay and install again rather than editing this file.\n"
        "# Rollback: schedule uninstall.\n"
        f"[Unit]\nDescription=ONEX lab alarm, {verb}\n"
        "\n[Service]\nType=oneshot\n"
        f"TimeoutStartSec={schedule.timeout_seconds}\n"
        + "".join(_assignment(name, value) for name, value in environment.items())
        + f"WorkingDirectory={root}\n"
        f"ExecStart={python} -m {NODE_MODULE} {verb}\n"
        f"StandardOutput=append:{state}/{_log_stem(verb)}.out.log\n"
        f"StandardError=append:{state}/{_log_stem(verb)}.err.log\n"
        f"SyslogIdentifier={schedule.unit_name}\n"
    )
    timer = (
        f"# every {schedule.interval_seconds} seconds\n"
        "[Unit]\nDescription=ONEX lab alarm tick\n"
        f"\n[Timer]\nOnBootSec={schedule.interval_seconds}s\n"
        f"OnUnitActiveSec={schedule.interval_seconds}s\n"
        f"Unit={schedule.unit_name}.service\n"
        "\n[Install]\nWantedBy=timers.target\n"
    )
    return service, timer


def render_launchd(
    overlay: ModelLabAlarmOverlay,
    host: ModelLabAlarmScheduleHost,
    *,
    omni_root: Path,
    home: Path,
    overlay_root: Path,
    verb: str = BROKER_LAG_VERB,
) -> bytes:
    """The launchd agent, as plist bytes."""
    schedule = overlay.schedule
    python = _safe(omni_root / host.venv / "bin" / "python", "venv interpreter")
    state = _safe(omni_root / schedule.state_directory, "state directory")
    return plistlib.dumps(
        {
            "Label": schedule.launchd_label,
            "ProgramArguments": [python, "-m", NODE_MODULE, verb],
            "EnvironmentVariables": _unit_environment(
                host, omni_root, home, overlay_root
            ),
            "WorkingDirectory": _safe(omni_root, "registry root"),
            "StartInterval": schedule.interval_seconds,
            "StandardOutPath": f"{state}/{_log_stem(verb)}.out.log",
            "StandardErrorPath": f"{state}/{_log_stem(verb)}.err.log",
        }
    )


class _Acts:
    """Every command and file change of the scheduler goes through here, so a dry run names exactly what a live one does.

    Dry, nothing runs and nothing changes: each call answers with the line saying what it would have done.
    """

    def __init__(self, run: Runner, dry_run: bool) -> None:
        self.run = run
        self.dry_run = dry_run

    def command(self, cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        if self.dry_run:
            return subprocess.CompletedProcess(
                cmd, 0, f"would run: {' '.join(cmd)}\n", ""
            )
        return self.run(cmd)

    def write(self, target: Path, body: bytes) -> str:
        if target.exists() and target.read_bytes() == body:
            return f"{target.name} unchanged\n"
        if self.dry_run:
            return f"would write: {target}\n"
        target.write_bytes(body)
        return f"wrote {target}\n"

    def remove(self, target: Path) -> str:
        if not target.exists():
            return ""
        if self.dry_run:
            return f"would remove: {target}\n"
        target.unlink()
        return f"removed {target}\n"

    def mkdir(self, path: Path) -> str:
        if path.is_dir():
            return ""
        if self.dry_run:
            return f"would create directory: {path}\n"
        path.mkdir(parents=True, exist_ok=True)
        return ""


class LabAlarmScheduler:
    """Install, remove and run the schedule on one declared host."""

    def __init__(
        self,
        *,
        overlay: ModelLabAlarmOverlay,
        home: Path,
        run: Runner = run_command,
        uid: int | None = None,
        verb: str = BROKER_LAG_VERB,
    ) -> None:
        self.verb = verb
        self.overlay = overlay
        self.home = home
        self.run = run
        self.uid = os.getuid() if uid is None else uid
        schedule = overlay.schedule
        self.service_name = f"{schedule.unit_name}.service"
        self.timer_name = f"{schedule.unit_name}.timer"
        self.unit_dir = home / ".config/systemd/user"
        self.plist = home / "Library/LaunchAgents" / f"{schedule.launchd_label}.plist"
        self.target = f"gui/{self.uid}/{schedule.launchd_label}"

    def _declared(
        self, name: str
    ) -> ModelLabAlarmScheduleHost | ModelLabAlarmScheduleResult:
        host = self.overlay.schedule.host(name)
        if host is not None:
            return host
        return ModelLabAlarmScheduleResult(
            exit_code=1,
            stderr=f"{name}: not in the {NODE_NAME} overlay's schedule hosts, so the schedule is not declared for it\n",
        )

    def install(
        self, name: str, *, omni_root: Path, overlay_root: Path, dry_run: bool = False
    ) -> ModelLabAlarmScheduleResult:
        host = self._declared(name)
        if isinstance(host, ModelLabAlarmScheduleResult):
            return host
        if not omni_root.is_absolute():
            return ModelLabAlarmScheduleResult(
                exit_code=1,
                stderr=f"registry root {omni_root} is not an absolute path; the schedule installs from the registry root\n",
            )
        try:
            if host.scheduler == "launchd":
                rendered = render_launchd(
                    self.overlay,
                    host,
                    omni_root=omni_root,
                    home=self.home,
                    overlay_root=overlay_root,
                    verb=self.verb,
                )
                files = [(self.plist, rendered)]
                refuse_worktree_plists({self.plist.name: rendered})
            else:
                service, timer = render_systemd(
                    self.overlay,
                    host,
                    omni_root=omni_root,
                    home=self.home,
                    overlay_root=overlay_root,
                    verb=self.verb,
                )
                files = [
                    (self.unit_dir / self.service_name, service.encode("utf-8")),
                    (self.unit_dir / self.timer_name, timer.encode("utf-8")),
                ]
                refuse_worktree_roots(
                    {target.name: body.decode("utf-8") for target, body in files}
                )
        except ValueError as exc:
            return ModelLabAlarmScheduleResult(exit_code=1, stderr=f"{exc}\n")
        acts = _Acts(self.run, dry_run)
        rendered_text = "".join(body.decode("utf-8") + "\n" for _, body in files)
        output = rendered_text if dry_run else ""
        python = omni_root / host.venv / "bin" / "python"
        if not dry_run and not python.is_file():
            return ModelLabAlarmScheduleResult(
                exit_code=1, stderr=f"no venv interpreter at {python}\n"
            )
        probe = ", ".join((f"{NODE_MODULE}.__main__", *RUNTIME_IMPORTS))
        started = acts.command([str(python), "-c", f"import {probe}"])
        output += started.stdout
        if started.returncode:
            return ModelLabAlarmScheduleResult(
                exit_code=1,
                stderr=(
                    f"{python} cannot import {probe} (exit {started.returncode}); "
                    f"the run would not start\n{started.stderr}"
                ),
            )
        output += acts.mkdir(omni_root / self.overlay.schedule.state_directory)
        for target, body in files:
            output += acts.mkdir(target.parent)
            output += acts.write(target, body)
        done = self._activate(host, output, acts)
        return done.model_copy(update={"rendered": rendered_text}) if dry_run else done

    def _activate(
        self,
        host: ModelLabAlarmScheduleHost,
        output: str,
        acts: _Acts,
    ) -> ModelLabAlarmScheduleResult:
        if host.scheduler == "launchd":
            # A loaded agent keeps its old definition until it is booted out.
            output += acts.command(["launchctl", "bootout", self.target]).stdout
            steps = [["launchctl", "bootstrap", f"gui/{self.uid}", str(self.plist)]]
        else:
            steps = [
                ["systemctl", "--user", "daemon-reload"],
                ["systemctl", "--user", "enable", "--now", self.timer_name],
            ]
        for step in steps:
            done = acts.command(step)
            output += done.stdout
            if done.returncode:
                return ModelLabAlarmScheduleResult(
                    exit_code=done.returncode, stdout=output, stderr=done.stderr
                )
        if acts.dry_run:
            return ModelLabAlarmScheduleResult(exit_code=0, stdout=output)
        return ModelLabAlarmScheduleResult(
            exit_code=0,
            stdout=output
            + f"installed on {host.name}: every {self.overlay.schedule.interval_seconds} seconds\n",
        )

    def uninstall(
        self, name: str, *, dry_run: bool = False
    ) -> ModelLabAlarmScheduleResult:
        """The rollback: stop the schedule and remove its unit files."""
        host = self._declared(name)
        if isinstance(host, ModelLabAlarmScheduleResult):
            return host
        acts = _Acts(self.run, dry_run)
        output = ""
        if host.scheduler == "launchd":
            done = acts.command(["launchctl", "bootout", self.target])
            output += done.stdout
            output += acts.remove(self.plist)
            return ModelLabAlarmScheduleResult(exit_code=0, stdout=output)
        done = acts.command(
            ["systemctl", "--user", "disable", "--now", self.timer_name]
        )
        output += done.stdout
        for unit in (self.timer_name, self.service_name):
            output += acts.remove(self.unit_dir / unit)
        reloaded = acts.command(["systemctl", "--user", "daemon-reload"])
        return ModelLabAlarmScheduleResult(
            exit_code=reloaded.returncode,
            stdout=output + reloaded.stdout,
            stderr=reloaded.stderr,
        )

    def run_now(
        self, name: str, *, dry_run: bool = False
    ) -> ModelLabAlarmScheduleResult:
        host = self._declared(name)
        if isinstance(host, ModelLabAlarmScheduleResult):
            return host
        command = (
            ["launchctl", "kickstart", self.target]
            if host.scheduler == "launchd"
            else ["systemctl", "--user", "start", self.service_name]
        )
        done = _Acts(self.run, dry_run).command(command)
        return ModelLabAlarmScheduleResult(
            exit_code=done.returncode,
            stdout=done.stdout or f"ran the schedule on {name} once\n",
            stderr=done.stderr,
        )

    def status(self, name: str) -> ModelLabAlarmScheduleResult:
        host = self._declared(name)
        if isinstance(host, ModelLabAlarmScheduleResult):
            return host
        command = (
            ["launchctl", "print", self.target]
            if host.scheduler == "launchd"
            else ["systemctl", "--user", "is-enabled", self.timer_name]
        )
        done = self.run(command)
        return ModelLabAlarmScheduleResult(
            exit_code=0 if done.returncode == 0 else 1,
            stdout=done.stdout or done.stderr,
        )


__all__ = [
    "BROKER_LAG_VERB",
    "LabAlarmScheduler",
    "ModelLabAlarmScheduleResult",
    "render_launchd",
    "render_systemd",
    "run_command",
]
