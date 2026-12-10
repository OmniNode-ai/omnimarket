# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scheduled readback: render, install, remove and read a systemd user timer on the observer host.

The cadence is the contract's ``schedule`` block. The timer runs ``readback --emit`` for the observer host, so every
interval one reading of each lab_hosts row goes to the bus. ``uninstall`` is the rollback: it stops the timer and removes
its two unit files, and changes nothing else. Paths come from the command line, none is written here.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

NODE_MODULE = "omnimarket.nodes.node_host_observability_install_effect"
CONTRACT_PATH = Path(__file__).resolve().parents[1] / "contract.yaml"
OVERLAY_ROOTS_ENV = "ONEX_SKILL_OVERLAY_ROOTS"
_SAFE_PATH = re.compile(r"^[A-Za-z0-9_@+=:,./~-]+$")
Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


class ModelReadbackSchedule(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    unit_name: str = Field(min_length=1)
    state_directory: str = Field(min_length=1)
    timeout_seconds: int = Field(ge=1)
    interval_seconds: int = Field(ge=1)


def load_schedule(path: Path = CONTRACT_PATH) -> ModelReadbackSchedule:
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return ModelReadbackSchedule.model_validate(contract["schedule"])


def run_command(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            list(command), capture_output=True, text=True, check=False
        )
    except FileNotFoundError as exc:
        return subprocess.CompletedProcess(list(command), 127, "", str(exc))


def _safe(path: Path | str, what: str) -> str:
    text = str(path)
    if not _SAFE_PATH.match(text):
        raise ValueError(
            f"{what} {text!r} holds a character a unit line cannot carry unquoted"
        )
    return text


def render_systemd(
    schedule: ModelReadbackSchedule,
    *,
    host: str,
    omni_root: Path,
    python: Path,
    overlay_root: Path,
    overlay_file: Path | None = None,
    environment_file: Path | None = None,
) -> tuple[str, str]:
    """The service and timer text. The timer starts the next run ``interval_seconds`` after the last one began."""
    root = _safe(omni_root, "registry root")
    interpreter = _safe(python, "interpreter")
    state = _safe(omni_root / schedule.state_directory, "state directory")
    host_name = _safe(host, "host")
    overlay_arg = (
        f" --overlay {_safe(overlay_file, 'overlay file')}" if overlay_file else ""
    )
    # The host's own bus settings live in a file it keeps; a leading dash makes a missing file no error for the unit.
    env_line = (
        f"EnvironmentFile=-{_safe(environment_file, 'environment file')}\n"
        if environment_file
        else ""
    )
    service = (
        "# Rendered by the host observability node (schedule install); the node contract owns the\n"
        "# cadence, so change the contract and install again rather than editing this file.\n"
        "# Rollback: schedule uninstall.\n"
        "[Unit]\nDescription=ONEX lab host health readback (reads Prometheus, emits one reading)\n"
        "\n[Service]\nType=oneshot\n"
        f"TimeoutStartSec={schedule.timeout_seconds}\n"
        f'Environment="{OVERLAY_ROOTS_ENV}={_safe(overlay_root, "overlay root")}"\n'
        + env_line
        + f"WorkingDirectory={root}\n"
        f"ExecStart={interpreter} -m {NODE_MODULE} readback --host {host_name}{overlay_arg} --emit\n"
        f"StandardOutput=append:{state}/readback.out.log\n"
        f"StandardError=append:{state}/readback.err.log\n"
        f"SyslogIdentifier={schedule.unit_name}\n"
    )
    timer = (
        f"# One readback every {schedule.interval_seconds} s.\n"
        "[Unit]\nDescription=ONEX lab host health readback tick\n"
        f"\n[Timer]\nOnActiveSec={schedule.interval_seconds}s\n"
        f"OnUnitActiveSec={schedule.interval_seconds}s\n"
        "AccuracySec=1s\n"
        f"Unit={schedule.unit_name}.service\n"
        "\n[Install]\nWantedBy=timers.target\n"
    )
    return service, timer


class ReadbackScheduler:
    """Install, remove, run and read the readback timer for the current user."""

    def __init__(
        self, schedule: ModelReadbackSchedule, home: Path, run: Runner = run_command
    ) -> None:
        self.schedule = schedule
        self.run = run
        self.service_name = f"{schedule.unit_name}.service"
        self.timer_name = f"{schedule.unit_name}.timer"
        self.unit_dir = home / ".config/systemd/user"

    def install(
        self,
        *,
        host: str,
        omni_root: Path,
        python: Path,
        overlay_root: Path,
        overlay_file: Path | None,
        dry_run: bool,
        environment_file: Path | None = None,
    ) -> tuple[int, str]:
        try:
            service, timer = render_systemd(
                self.schedule,
                host=host,
                omni_root=omni_root,
                python=python,
                overlay_root=overlay_root,
                overlay_file=overlay_file,
                environment_file=environment_file,
            )
        except ValueError as exc:
            return 1, f"{exc}\n"
        if dry_run:
            return 0, service + "\n" + timer
        (omni_root / self.schedule.state_directory).mkdir(parents=True, exist_ok=True)
        self.unit_dir.mkdir(parents=True, exist_ok=True)
        out = ""
        for name, text in ((self.service_name, service), (self.timer_name, timer)):
            target = self.unit_dir / name
            if target.exists() and target.read_text(encoding="utf-8") == text:
                out += f"{name} unchanged\n"
            else:
                target.write_text(text, encoding="utf-8")
                out += f"wrote {target}\n"
        for step in (
            ["systemctl", "--user", "daemon-reload"],
            ["systemctl", "--user", "enable", "--now", self.timer_name],
        ):
            done = self.run(step)
            out += done.stdout
            if done.returncode:
                return done.returncode, out + done.stderr
        return (
            0,
            out + f"installed: one readback every {self.schedule.interval_seconds} s\n",
        )

    def uninstall(self) -> tuple[int, str]:
        out = self.run(
            ["systemctl", "--user", "disable", "--now", self.timer_name]
        ).stdout
        for name in (self.timer_name, self.service_name):
            target = self.unit_dir / name
            if target.exists():
                target.unlink()
                out += f"removed {target}\n"
        done = self.run(["systemctl", "--user", "daemon-reload"])
        return done.returncode, out + done.stdout

    def status(self) -> tuple[int, str]:
        done = self.run(["systemctl", "--user", "is-active", self.timer_name])
        return (0 if done.returncode == 0 else 1), done.stdout or done.stderr

    def run_now(self) -> tuple[int, str]:
        done = self.run(["systemctl", "--user", "start", self.service_name])
        return done.returncode, done.stdout or f"ran {self.service_name} once\n"


def schedule_main(argv: Sequence[str], run: Runner = run_command) -> int:
    parser = argparse.ArgumentParser(
        prog="node_host_observability_install_effect schedule"
    )
    parser.add_argument(
        "verb", choices=("dry-run", "install", "uninstall", "status", "run-now")
    )
    parser.add_argument("--host", default="")
    parser.add_argument("--omni-root", default="")
    parser.add_argument("--python", default="")
    parser.add_argument("--overlay-root", default="")
    parser.add_argument("--overlay", default="")
    parser.add_argument("--environment-file", default="")
    parser.add_argument("--home", default=str(Path.home()))
    args = parser.parse_args(list(argv))
    scheduler = ReadbackScheduler(load_schedule(), Path(args.home), run)
    if args.verb == "uninstall":
        code, text = scheduler.uninstall()
    elif args.verb == "status":
        code, text = scheduler.status()
    elif args.verb == "run-now":
        code, text = scheduler.run_now()
    else:
        missing = [
            flag
            for flag, value in (
                ("--host", args.host),
                ("--omni-root", args.omni_root),
                ("--python", args.python),
                ("--overlay-root", args.overlay_root),
            )
            if not value
        ]
        if missing:
            sys.stderr.write(f"schedule {args.verb} needs {', '.join(missing)}\n")
            return 2
        code, text = scheduler.install(
            host=args.host,
            omni_root=Path(args.omni_root),
            python=Path(args.python),
            overlay_root=Path(args.overlay_root),
            overlay_file=Path(args.overlay) if args.overlay else None,
            dry_run=args.verb == "dry-run",
            environment_file=Path(args.environment_file)
            if args.environment_file
            else None,
        )
    sys.stdout.write(text)
    return code
