# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Install the canonical clone sync agent of a host (launchd agent or systemd user timer).

Moved from the private host installer's ``canonical-clone-sync`` units. The agent runs omniclaude's sync engine through
omnimarket's dirty-converge node from the registry's dispatch venv. Each platform gives the tick, in its own
environment, ``OMNI_HOME``, the workspace configuration root, and each key of the unit's declared ``environment``:
that carries ``ONEX_SKILL_OVERLAY_ROOTS``, so the tick finds the lab alarm delivery overlay.

The tick runs from the registry root, because the delivery overlay names its alert-channel library and its state file
relative to it: a unit that ran from the home directory delivered no alarm. A clone that holds local work is refused
and alarmed, never reset. The systemd unit writes to the journal, so
``journalctl --user -u onex-canonical-clone-sync.service`` shows each REFUSED line with the outcome of its alarm.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.handlers.adapter_work_ledger_rows_reader import INTERPRETER_ENV
from omnimarket.handlers.rules_unit_roots import (
    UnitProjectWorktreeError,
    UnitRootRefusedError,
    refuse_worktree_plists,
    refuse_worktree_roots,
    under_worktrees,
)
from omnimarket.nodes.node_host_installer_clone_sync_units.models.model_clone_sync_units import (
    ModelCloneSyncUnitsRequest,
    ModelCloneSyncUnitsResult,
)

NODE_DIR = Path(__file__).resolve().parents[1]
IMPORT_PROBE = (
    "import importlib, pathlib, sys; m = importlib.import_module(sys.argv[1]); "
    "assert len(sys.argv) < 3 or pathlib.Path(m.__file__).resolve().is_relative_to(pathlib.Path(sys.argv[2]).resolve()), "
    "'module is not imported from the pinned checkout'"
)
LOG_STEM = "canonical-clone-sync"

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


def run_command(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            check=False,
            timeout=180,
            env=scrub_git_location_env(os.environ),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(list(argv), 127, "", str(exc))


def tail(log: Path, count: int) -> str:
    """The last ``count`` lines of ``log``, or ``(absent)`` when it cannot be read."""
    try:
        lines = log.read_text(encoding="utf-8").splitlines(keepends=True)
    except OSError:
        return "(absent)\n"
    return "".join(lines[-count:])


def reader_command_line(unit_file: Path) -> str:
    """Whether the installed unit declares the interpreter the bus-backed claims reader uses."""
    variable = INTERPRETER_ENV
    text = unit_file.read_text(encoding="utf-8") if unit_file.is_file() else ""
    return f"{variable} {'declared' if variable in text else 'MISSING'}\n"


def load_units() -> dict[str, dict[str, Any]]:
    declared = yaml.safe_load((NODE_DIR / "contract.yaml").read_text(encoding="utf-8"))
    return dict(declared["units"])


def agent_environment(
    request: ModelCloneSyncUnitsRequest, unit: dict[str, Any]
) -> dict[str, str]:
    """The environment both platforms give the engine; every value is declared or derived."""
    state = request.onex_state_dir or f"{request.registry_root}/.onex_state"
    env = {
        "HOME": request.home,
        "OMNI_HOME": request.registry_root,
        "ONEX_STATE_DIR": state,
        "PATH": f"{request.home}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
    }
    python = (
        Path(request.project_path) / str(unit["project_interpreter"])
        if request.project_path
        else Path(request.registry_root) / str(unit["interpreter"])
    )
    values = {
        "home": request.home,
        "registry_root": request.registry_root,
        "workspace_config_root": request.workspace_config_root,
        "overlays_root": request.overlay_roots
        or f"{request.registry_root}/overlays/overlays",
        "python": shlex.quote(str(python)),
    }
    for name, template in (unit.get("environment") or {}).items():
        value = str(template)
        for key, replacement in values.items():
            value = value.replace("{" + key + "}", replacement)
        env[str(name)] = value
    return env


def render_plist(
    request: ModelCloneSyncUnitsRequest, unit: dict[str, Any], python: Path, state: Path
) -> str:
    env = agent_environment(request, unit)
    entries = "".join(
        f"    <key>{escape(k)}</key><string>{escape(v)}</string>\n"
        for k, v in env.items()
    )
    log = escape(str(state / LOG_STEM))
    schedule = unit["schedule"]
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        "<!-- Canonical clone sync, rendered by node_host_installer_clone_sync_units.\n"
        "     The bus reader configuration is declared for the tick's claims check. -->\n"
        '<plist version="1.0">\n<dict>\n'
        f"  <key>Label</key><string>{escape(str(unit['label']))}</string>\n"
        "  <key>ProgramArguments</key>\n  <array>\n"
        f"    <string>{escape(str(python))}</string>\n"
        f"    <string>-m</string>\n    <string>{escape(str(unit['module']))}</string>\n"
        "  </array>\n"
        f"  <key>StartInterval</key><integer>{int(schedule['start_interval'])}</integer>\n"
        f"  <key>RunAtLoad</key>{'<true/>' if schedule['run_at_load'] else '<false/>'}\n"
        "  <key>KeepAlive</key><false/>\n"
        f"  <key>EnvironmentVariables</key>\n  <dict>\n{entries}  </dict>\n"
        f"  <key>WorkingDirectory</key><string>{escape(request.registry_root)}</string>\n"
        f"  <key>StandardOutPath</key><string>{log}.out.log</string>\n"
        f"  <key>StandardErrorPath</key><string>{log}.err.log</string>\n"
        "</dict>\n</plist>\n"
    )


def render_systemd(
    request: ModelCloneSyncUnitsRequest, unit: dict[str, Any], python: Path
) -> tuple[str, str]:
    env = agent_environment(request, unit)
    name = str(unit["unit_name"])
    service = (
        "# Canonical clone sync, rendered by node_host_installer_clone_sync_units (unit\n"
        f"# {request.unit}). Exit 3 is the engine's refusal bound, not a crash.\n"
        "[Unit]\nDescription=ONEX canonical clone sync (converges a long-refused dirty clone)\n"
        "\n[Service]\nType=oneshot\n"
        f"TimeoutStartSec={int(unit['timeout_seconds'])}\n"
        "SuccessExitStatus=3\n"
        + "".join(f"Environment={shlex.quote(f'{k}={v}')}\n" for k, v in env.items())
        + f"WorkingDirectory={request.registry_root}\n"
        f"ExecStart={shlex.quote(str(python))} -m {unit['module']}\n"
        "StandardOutput=journal\nStandardError=journal\n"
        f"SyslogIdentifier={name}\n"
    )
    seconds = int(unit["schedule"]["on_unit_active_seconds"])
    timer = (
        f"# {unit['schedule']['description']}\n"
        "[Unit]\nDescription=ONEX canonical clone sync tick\n"
        f"\n[Timer]\nOnBootSec=60\nOnUnitActiveSec={seconds}\nUnit={name}.service\n"
        "\n[Install]\nWantedBy=timers.target\n"
    )
    return service, timer


class HandlerCloneSyncUnits:
    """``handle(request) -> result``: install, inspect or remove the clone sync agent of one host."""

    def __init__(self, runner: Runner = run_command) -> None:
        self._command = runner

    def handle(self, request: ModelCloneSyncUnitsRequest) -> ModelCloneSyncUnitsResult:
        try:
            return self._handle(request)
        except ValueError as exc:
            return ModelCloneSyncUnitsResult(
                unit=request.unit,
                mode=request.mode,
                status="refused",
                exit_code=1,
                reason=str(exc),
                stderr=f"{exc}\n",
            )
        except OSError as exc:
            return ModelCloneSyncUnitsResult(
                unit=request.unit,
                mode=request.mode,
                status="failure",
                exit_code=1,
                stderr=f"{exc}\n",
            )

    def _handle(self, request: ModelCloneSyncUnitsRequest) -> ModelCloneSyncUnitsResult:
        unit = load_units()[request.unit]
        home, root = Path(request.home), Path(request.registry_root)
        state = root / str(unit["state_directory"])
        python = (
            Path(request.project_path) / str(unit["project_interpreter"])
            if request.project_path
            else root / str(unit["interpreter"])
        )
        revision = ""
        launchd = unit["platform"] == "launchd"
        out: list[str] = []
        rendered: dict[str, str] = {}

        def result(
            code: int = 0, reason: str = "", changed: bool = False, stderr: str = ""
        ) -> ModelCloneSyncUnitsResult:
            return ModelCloneSyncUnitsResult(
                unit=request.unit,
                mode=request.mode,
                status="refused" if reason else ("failure" if code else "success"),
                exit_code=code,
                reason=reason,
                stdout="".join(out),
                stderr=stderr or reason,
                changed=changed,
                rendered=rendered,
                project=request.project_path,
                revision=revision,
            )

        if launchd:
            label = str(unit["label"])
            plist = home / "Library/LaunchAgents" / f"{label}.plist"
            target = f"gui/{self._command(['id', '-u']).stdout.strip()}/{label}"
            domain = target.rsplit("/", 1)[0]
        else:
            name = str(unit["unit_name"])
            service_name, timer_name = f"{name}.service", f"{name}.timer"
            unit_dir = home / ".config/systemd/user"

        if request.mode == "status":
            if launchd:
                loaded = self._command(["launchctl", "print", target])
                out.append(
                    f"{'NOT LOADED' if loaded.returncode else 'LOADED'} {label}\n"
                )
                for line in loaded.stdout.splitlines():
                    if re.match(r"^\s+(runs|last exit code|state|pid) ", line):
                        out.append(line + "\n")
                out.append(reader_command_line(plist))
                for log in (
                    state / f"{LOG_STEM}.out.log",
                    state / f"{LOG_STEM}.err.log",
                ):
                    out.append(f"--- {log}\n{tail(log, 5)}")
                return result(1 if loaded.returncode else 0)
            active = self._command(["systemctl", "--user", "is-active", timer_name])
            out.append(
                f"{'LOADED' if active.returncode == 0 else 'NOT LOADED'} {timer_name}\n"
            )
            timers = self._command(
                ["systemctl", "--user", "list-timers", timer_name, "--no-pager"]
            )
            out.append(timers.stdout)
            out.append(reader_command_line(unit_dir / service_name))
            journal = self._command(
                ["journalctl", "--user", "-u", service_name, "-n", "20", "--no-pager"]
            )
            out.append(
                f"--- journalctl --user -u {service_name}\n{journal.stdout or '(absent)\n'}"
            )
            return result(
                1
                if active.returncode or timers.returncode or journal.returncode
                else 0,
                stderr=active.stderr + timers.stderr + journal.stderr,
            )

        if request.mode == "uninstall":
            if launchd:
                self._command(["launchctl", "bootout", target])
                plist.unlink(missing_ok=True)
                out.append(
                    f"removed {label} (the logs under {state} are left in place)\n"
                )
            else:
                self._command(["systemctl", "--user", "disable", "--now", timer_name])
                (unit_dir / service_name).unlink(missing_ok=True)
                (unit_dir / timer_name).unlink(missing_ok=True)
                self._command(["systemctl", "--user", "daemon-reload"])
                out.append(
                    f"removed {timer_name} and {service_name} "
                    f"(the journal and {state} are left in place)\n"
                )
            return result(changed=True)

        if request.mode == "run-now":
            started = (
                self._command(["launchctl", "kickstart", "-k", target])
                if launchd
                else self._command(["systemctl", "--user", "start", service_name])
            )
            out.append(started.stdout)
            if not launchd:
                journal = self._command(
                    [
                        "journalctl",
                        "--user",
                        "-u",
                        service_name,
                        "-n",
                        "5",
                        "--no-pager",
                    ]
                )
                out.append(f"--- journalctl --user -u {service_name}\n{journal.stdout}")
                return result(
                    started.returncode or journal.returncode,
                    stderr=started.stderr + journal.stderr,
                )
            return result(started.returncode, stderr=started.stderr)

        engine = root / str(unit["engine"])
        if not engine.is_file():
            return result(
                1,
                f"the engine {engine} is absent: the registry has no omniclaude clone",
            )
        if request.project_path or request.expected_revision:
            revision = self._pinned_revision(request, unit)
        if request.mode == "install":
            probe_argv = [str(python), "-I", "-c", IMPORT_PROBE, str(unit["module"])]
            if request.project_path:
                probe_argv.append(str(Path(request.project_path) / "src"))
            probe = self._command(probe_argv)
            if probe.returncode:
                return result(
                    1,
                    f"{unit['module']} does not import under {python}:\n{probe.stderr[-600:]}",
                )

        if launchd:
            text = render_plist(request, unit, python, state)
            refuse_worktree_plists({label: text.encode("utf-8")})
            rendered[f"{label}.plist"] = text
            if request.mode == "dry-run":
                out.append(text)
                return result()
            state.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="clone-sync-units-") as scratch:
                staged = Path(scratch) / f"{label}.plist"
                staged.write_text(text, encoding="utf-8")
                lint = self._command(["plutil", "-lint", str(staged)])
                if lint.returncode:
                    return result(1, lint.stdout + lint.stderr)
            self._command(["launchctl", "bootout", target])
            plist.parent.mkdir(parents=True, exist_ok=True)
            plist.write_text(text, encoding="utf-8")
            plist.chmod(0o600)
            booted = self._command(["launchctl", "bootstrap", domain, str(plist)])
            out.append(booted.stdout)
            return result(booted.returncode, changed=True, stderr=booted.stderr)

        service, timer = render_systemd(request, unit, python)
        refuse_worktree_roots({service_name: service})
        rendered[service_name] = service
        rendered[timer_name] = timer
        if request.mode == "dry-run":
            out.append(service + timer)
            return result()
        unit_dir.mkdir(parents=True, exist_ok=True)
        state.mkdir(parents=True, exist_ok=True)
        (unit_dir / service_name).write_text(service, encoding="utf-8")
        (unit_dir / timer_name).write_text(timer, encoding="utf-8")
        for argv in (
            ["systemctl", "--user", "daemon-reload"],
            ["systemctl", "--user", "enable", "--now", timer_name],
        ):
            done = self._command(argv)
            if done.returncode:
                return result(done.returncode, changed=True, stderr=done.stderr)
        listed = self._command(
            ["systemctl", "--user", "list-timers", timer_name, "--no-pager"]
        )
        out.append(listed.stdout)
        if listed.returncode or timer_name not in listed.stdout:
            return result(
                listed.returncode or 1,
                changed=True,
                stderr=f"{timer_name} is not listed by list-timers after the install:\n{listed.stdout}{listed.stderr}",
            )
        started = self._command(["systemctl", "--user", "start", service_name])
        journal = self._command(
            ["journalctl", "--user", "-u", service_name, "-n", "5", "--no-pager"]
        )
        out.append(f"--- journalctl --user -u {service_name}\n{journal.stdout}")
        if started.returncode or journal.returncode:
            return result(
                started.returncode or journal.returncode,
                changed=True,
                stderr=started.stderr + journal.stderr,
            )
        out.append(f"installed {timer_name}: {unit['schedule']['description']}\n")
        return result(changed=True)

    def _pinned_revision(
        self, request: ModelCloneSyncUnitsRequest, unit: dict[str, Any]
    ) -> str:
        """A branch install runs a clean, durable checkout at the full requested commit."""
        if not request.project_path or not request.expected_revision:
            raise ValueError(
                "a branch install requires project_path and expected_revision"
            )
        project = Path(request.project_path)
        if not project.is_absolute():
            raise ValueError("project_path must be absolute")
        if under_worktrees(str(project)):
            raise UnitRootRefusedError(request.unit, [str(project)])
        directories = self._command(
            [
                "git",
                "-C",
                str(project),
                "rev-parse",
                "--path-format=absolute",
                "--git-dir",
                "--git-common-dir",
            ]
        )
        roots = directories.stdout.splitlines()
        if directories.returncode or len(roots) != 2:
            raise ValueError(f"{project} is not a git checkout")
        if Path(roots[0]).resolve() != Path(roots[1]).resolve():
            raise UnitProjectWorktreeError(request.unit, str(project))
        head = self._command(["git", "-C", str(project), "rev-parse", "HEAD"])
        revision = head.stdout.strip()
        if head.returncode or revision != request.expected_revision:
            raise ValueError(
                f"{project} is at {revision or 'an unread revision'}, not {request.expected_revision}"
            )
        dirty = self._command(
            [
                "git",
                "-C",
                str(project),
                "status",
                "--porcelain=v1",
                "--untracked-files=all",
            ]
        )
        if dirty.returncode or dirty.stdout.strip():
            raise ValueError(
                f"{project} is not clean; the installed code must equal {revision}"
            )
        if not (project / str(unit["entry_file"])).is_file():
            raise ValueError(f"{project} does not carry {unit['module']}")
        return revision
