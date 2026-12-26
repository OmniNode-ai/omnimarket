# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The node's own every-minute schedule: render, install and uninstall the systemd user timer that runs the readback.

The cadence is the contract's ``schedule`` block; the interpreter, the registry root, the overlay file and the
overlay roots are named at install time, so the code holds none. ``uninstall`` is the rollback.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

NODE_MODULE = __package__.rsplit(".", 1)[0]
CONTRACT_PATH = Path(__file__).resolve().parents[1] / "contract.yaml"
_SAFE_PATH = re.compile(r"^[A-Za-z0-9_@+=:,./~-]+$")

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


class ModelReadbackCadence(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    on_calendar: str
    persistent: bool
    description: str


class ModelReadbackSchedule(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    unit_name: str = Field(min_length=1)
    state_directory: str
    timeout_seconds: int = Field(ge=1)
    cadence: ModelReadbackCadence


class ModelScheduleResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    exit_code: int
    stdout: str = ""
    stderr: str = ""


def run_command(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            list(command), capture_output=True, text=True, check=False
        )
    except FileNotFoundError as exc:
        return subprocess.CompletedProcess(list(command), 127, "", str(exc))


def load_schedule(path: Path = CONTRACT_PATH) -> ModelReadbackSchedule:
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return ModelReadbackSchedule.model_validate(contract["schedule"])


def _safe(value: str | Path, what: str) -> str:
    text = str(value)
    if not _SAFE_PATH.match(text):
        raise ValueError(
            f"{what} {text!r} holds a character a unit line cannot carry unquoted"
        )
    return text


def render_systemd(
    schedule: ModelReadbackSchedule,
    *,
    python: Path,
    omni_root: Path,
    observer_host: str,
    overlay_file: Path,
    overlay_env: str,
    path_env: str,
    workspace_root: Path | None = None,
    settings_env_file: Path | None = None,
) -> tuple[str, str]:
    """The systemd user service and timer text."""
    state = _safe(omni_root / schedule.state_directory, "state directory")
    cadence = schedule.cadence
    # A user unit inherits nothing from the installing shell: what a run reads its settings through is written here.
    declaration = ""
    if settings_env_file is not None:
        # The dash lets a run start without the file, so it can raise the missing setting alarm.
        declaration += f"EnvironmentFile=-{_safe(settings_env_file, 'settings environment file')}\n"
    service = (
        "# Rendered by the host observability node (schedule install); the node contract owns the\n"
        "# cadence, so change the contract and install again rather than editing this file.\n"
        "# Rollback: schedule uninstall.\n"
        "[Unit]\nDescription=ONEX lab host readback (reads Prometheus, publishes on the bus)\n"
        "\n[Service]\nType=oneshot\n"
        f"TimeoutStartSec={schedule.timeout_seconds}\n"
        f"Environment={overlay_env}={_safe(overlay_file, 'overlay file')}\n"
        f"Environment=OMNI_HOME={_safe(omni_root, 'registry root')}\n"
        f"Environment=ONEX_WORKSPACE_CONFIG_ROOT={_safe(workspace_root or omni_root, 'workspace root')}\n"
        f"Environment=PATH={_safe(path_env, 'path')}\n"
        f"{declaration}"
        f"WorkingDirectory={_safe(omni_root, 'registry root')}\n"
        f"ExecStart={_safe(python, 'interpreter')} -m {NODE_MODULE} readback --publish --host {_safe(observer_host, 'host')}\n"
        f"StandardOutput=append:{state}/readback.out.log\n"
        f"StandardError=append:{state}/readback.err.log\n"
        f"SyslogIdentifier={schedule.unit_name}\n"
    )
    timer = (
        f"# {cadence.description}\n"
        "[Unit]\nDescription=ONEX lab host readback tick\n"
        f"\n[Timer]\nOnCalendar={cadence.on_calendar}\n"
        f"Persistent={'true' if cadence.persistent else 'false'}\n"
        f"Unit={schedule.unit_name}.service\n"
        "\n[Install]\nWantedBy=timers.target\n"
    )
    return service, timer


class ReadbackScheduler:
    """Install, remove and run the readback schedule on the observer host."""

    def __init__(
        self,
        *,
        schedule: ModelReadbackSchedule,
        home: Path,
        run: Runner = run_command,
    ) -> None:
        self.schedule = schedule
        self.run = run
        self.service_name = f"{schedule.unit_name}.service"
        self.timer_name = f"{schedule.unit_name}.timer"
        self.unit_dir = home / ".config/systemd/user"

    def install(
        self,
        *,
        python: Path,
        omni_root: Path,
        observer_host: str,
        overlay_file: Path,
        overlay_env: str,
        path_env: str,
        workspace_root: Path | None = None,
        settings_env_file: Path | None = None,
        dry_run: bool = False,
    ) -> ModelScheduleResult:
        try:
            service, timer = render_systemd(
                self.schedule,
                python=python,
                omni_root=omni_root,
                observer_host=observer_host,
                overlay_file=overlay_file,
                overlay_env=overlay_env,
                path_env=path_env,
                workspace_root=workspace_root,
                settings_env_file=settings_env_file,
            )
        except ValueError as exc:
            return ModelScheduleResult(exit_code=1, stderr=f"{exc}\n")
        if dry_run:
            return ModelScheduleResult(exit_code=0, stdout=f"{service}\n{timer}\n")
        if settings_env_file is not None and not settings_env_file.is_file():
            return ModelScheduleResult(
                exit_code=1,
                stderr=f"no settings environment file at {settings_env_file}\n",
            )
        if not python.is_file():
            return ModelScheduleResult(
                exit_code=1, stderr=f"no interpreter at {python}\n"
            )
        started = self.run([str(python), "-c", f"import {NODE_MODULE}.__main__"])
        if started.returncode:
            return ModelScheduleResult(
                exit_code=1,
                stderr=f"{python} cannot import {NODE_MODULE}.__main__ (exit {started.returncode}); the run would not start\n{started.stderr}",
            )
        (omni_root / self.schedule.state_directory).mkdir(parents=True, exist_ok=True)
        output = ""
        self.unit_dir.mkdir(parents=True, exist_ok=True)
        for name, body in ((self.service_name, service), (self.timer_name, timer)):
            target = self.unit_dir / name
            if target.exists() and target.read_text(encoding="utf-8") == body:
                output += f"{name} unchanged\n"
            else:
                target.write_text(body, encoding="utf-8")
                output += f"wrote {target}\n"
        for step in (
            ["systemctl", "--user", "daemon-reload"],
            ["systemctl", "--user", "enable", "--now", self.timer_name],
        ):
            done = self.run(step)
            output += done.stdout
            if done.returncode:
                return ModelScheduleResult(
                    exit_code=done.returncode, stdout=output, stderr=done.stderr
                )
        return ModelScheduleResult(
            exit_code=0,
            stdout=output + f"installed: {self.schedule.cadence.description}\n",
        )

    def uninstall(self) -> ModelScheduleResult:
        """The rollback: stop the schedule and remove its unit files."""
        output = self.run(
            ["systemctl", "--user", "disable", "--now", self.timer_name]
        ).stdout
        for unit in (self.timer_name, self.service_name):
            target = self.unit_dir / unit
            if target.exists():
                target.unlink()
                output += f"removed {target}\n"
        reloaded = self.run(["systemctl", "--user", "daemon-reload"])
        return ModelScheduleResult(
            exit_code=reloaded.returncode,
            stdout=output + reloaded.stdout,
            stderr=reloaded.stderr,
        )

    def status(self) -> ModelScheduleResult:
        done = self.run(["systemctl", "--user", "is-enabled", self.timer_name])
        return ModelScheduleResult(
            exit_code=0 if done.returncode == 0 else 1,
            stdout=done.stdout or done.stderr,
        )
