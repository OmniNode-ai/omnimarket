# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The node's hourly systemd user timer: render, install, uninstall and run it on this host.

The cadence is the contract's ``schedule`` block. ``uninstall`` is the rollback: it stops the
timer, removes its two unit files and changes nothing else.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

NODE_MODULE = "omnimarket.nodes.node_stale_code_copy_effect"
_SAFE_PATH = re.compile(r"^[A-Za-z0-9_@+=:,./~-]+$")

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


class ModelStaleCopyCadence(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    on_calendar: str
    randomized_delay: str
    persistent: bool
    description: str


class ModelStaleCopySchedule(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    unit_name: str = Field(min_length=1)
    state_directory: str
    #: Where this user's systemd units live.
    unit_directory: str
    timeout_seconds: int = Field(ge=1)
    cadence: ModelStaleCopyCadence


def run_command(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            list(command), capture_output=True, text=True, check=False
        )
    except FileNotFoundError as exc:
        return subprocess.CompletedProcess(list(command), 127, "", str(exc))


def _safe(path: Path) -> str:
    text = str(path)
    if not _SAFE_PATH.match(text):
        raise ValueError(f"{text!r} holds a character a unit line cannot carry")
    return text


def render_systemd(
    schedule: ModelStaleCopySchedule,
    *,
    registry_root: Path,
    python: Path,
    extra_roots: Sequence[Path],
) -> tuple[str, str]:
    """The systemd user service and timer text."""
    root = _safe(registry_root)
    state = _safe(registry_root / schedule.state_directory)
    arguments = f"check --registry-root {root}" + "".join(
        f" --extra-root {_safe(extra)}" for extra in extra_roots
    )
    cadence = schedule.cadence
    service = (
        "# Rendered by schedule install; change the node contract and install again.\n"
        "[Unit]\nDescription=ONEX hourly stale code copy check\n"
        "\n[Service]\nType=oneshot\n"
        f"TimeoutStartSec={schedule.timeout_seconds}\n" + f"WorkingDirectory={root}\n"
        f"ExecStart={_safe(python)} -m {NODE_MODULE} {arguments}\n"
        f"StandardOutput=append:{state}/stale-code-copy.out.log\n"
        f"StandardError=append:{state}/stale-code-copy.err.log\n"
        f"SyslogIdentifier={schedule.unit_name}\n"
    )
    timer = (
        f"# {cadence.description}\n"
        "[Unit]\nDescription=ONEX hourly stale code copy tick\n"
        f"\n[Timer]\nOnCalendar={cadence.on_calendar}\n"
        f"RandomizedDelaySec={cadence.randomized_delay}\n"
        f"Persistent={'true' if cadence.persistent else 'false'}\n"
        f"Unit={schedule.unit_name}.service\n"
        "\n[Install]\nWantedBy=timers.target\n"
    )
    return service, timer


class StaleCopyScheduler:
    """Install, remove, read and run the hourly timer of this host's user."""

    def __init__(
        self,
        *,
        schedule: ModelStaleCopySchedule,
        run: Runner = run_command,
    ) -> None:
        self.schedule = schedule
        self.run = run
        self.service_name = f"{schedule.unit_name}.service"
        self.timer_name = f"{schedule.unit_name}.timer"
        self.unit_dir = Path(schedule.unit_directory).expanduser()

    def install(
        self, *, registry_root: Path, python: Path, extra_roots: Sequence[Path]
    ) -> tuple[int, str]:
        service, timer = render_systemd(
            self.schedule,
            registry_root=registry_root,
            python=python,
            extra_roots=extra_roots,
        )
        started = self.run([str(python), "-c", f"import {NODE_MODULE}.__main__"])
        if started.returncode:
            return 1, f"{python} cannot import {NODE_MODULE}; nothing installed\n"
        (registry_root / self.schedule.state_directory).mkdir(
            parents=True, exist_ok=True
        )
        self.unit_dir.mkdir(parents=True, exist_ok=True)
        (self.unit_dir / self.service_name).write_text(service, encoding="utf-8")
        (self.unit_dir / self.timer_name).write_text(timer, encoding="utf-8")
        for step in (("daemon-reload",), ("enable", "--now", self.timer_name)):
            done = self.run(["systemctl", "--user", *step])
            if done.returncode:
                return done.returncode, done.stderr
        return 0, f"installed {self.timer_name}: {self.schedule.cadence.description}\n"

    def uninstall(self) -> tuple[int, str]:
        self.run(["systemctl", "--user", "disable", "--now", self.timer_name])
        for name in (self.timer_name, self.service_name):
            (self.unit_dir / name).unlink(missing_ok=True)
        self.run(["systemctl", "--user", "daemon-reload"])
        return 0, f"uninstalled {self.timer_name}\n"

    def status(self) -> tuple[int, str]:
        done = self.run(
            ["systemctl", "--user", "list-timers", self.timer_name, "--all"]
        )
        return done.returncode, done.stdout or done.stderr

    def run_now(self) -> tuple[int, str]:
        done = self.run(["systemctl", "--user", "start", self.service_name])
        return done.returncode, done.stdout or done.stderr
