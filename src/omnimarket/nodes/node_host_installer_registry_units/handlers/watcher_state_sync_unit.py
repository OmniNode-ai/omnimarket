# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ``watcher_state_sync`` unit: keep a non-serve host's first-path PR watcher state file current.

The readers of the watcher state (the job-log filler, the review-gate probe, the landing join) read one file at
``<registry_root>/<state_path>``. The host that serves the watcher writes it; every other pool host gets it from here, a
systemd user timer that runs ``rsync -a --update <serve host>:<file> <file>`` every ``schedule.start_interval`` seconds.
The serve host is the request's ``watcher_serve_host``, the one setting that names it; the unit carries no host literal.
"""

from __future__ import annotations

import shlex
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from omnimarket.nodes.node_host_installer_registry_units.models.model_registry_units import (
    ModelRegistryUnitsRequest,
    ModelRegistryUnitsResult,
)

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


def render_state_sync(
    request: ModelRegistryUnitsRequest, unit: dict[str, Any]
) -> tuple[str, str]:
    """The service and timer text for one host; ValueError when the serve host is not named."""
    host = request.watcher_serve_host
    if not host:
        raise ValueError(
            f"{request.unit}: the install needs watcher_serve_host (--watcher-serve-host or ONEX_PR_WATCHER_SERVE_HOST), "
            "the host that serves the PR watcher"
        )
    label = str(unit["label"])
    target = Path(request.registry_root) / str(unit["state_path"])
    interval = int(unit["schedule"]["start_interval"])
    timeout = int(unit["schedule"].get("run_timeout_s") or interval)
    rsync = ["/usr/bin/rsync", *[str(a) for a in unit["rsync_args"]]]
    ssh = "ssh -o BatchMode=yes -o ConnectTimeout=10"
    exec_start = " ".join(
        shlex.quote(part)
        for part in (*rsync, "-e", ssh, f"{host}:{target}", str(target))
    )
    service = (
        f"# {label}: copy the PR watcher state from {host}, rendered by node_host_installer_registry_units.\n"
        f"[Unit]\nDescription={label}: copy the PR watcher state file from its serve host\n\n"
        f"[Service]\nType=oneshot\n"
        f"ExecStartPre=/usr/bin/mkdir -p {shlex.quote(str(target.parent))}\n"
        f"ExecStart={exec_start}\nTimeoutStartSec={timeout}\n"
    )
    timer = (
        f"[Unit]\nDescription={label} timer: {unit['schedule']['description']}\n\n"
        f"[Timer]\nOnActiveSec=1s\nOnUnitActiveSec={interval}\nUnit={label}.service\n\n"
        f"[Install]\nWantedBy=timers.target\n"
    )
    return service, timer


def run_state_sync(
    request: ModelRegistryUnitsRequest, unit: dict[str, Any], *, run: Runner
) -> ModelRegistryUnitsResult:
    """One request on one ``watcher_state_sync`` unit."""

    def result(
        code: int, out: str = "", err: str = "", rendered: str = ""
    ) -> ModelRegistryUnitsResult:
        return ModelRegistryUnitsResult(
            unit=request.unit,
            mode=request.mode,
            status="failure" if code else "success",
            exit_code=code,
            stdout=out,
            stderr=err,
            rendered=rendered,
            project=str(request.registry_root),
        )

    label = str(unit["label"])
    unit_dir = Path(request.home) / ".config/systemd/user"
    service_path = unit_dir / f"{label}.service"
    timer_path = unit_dir / f"{label}.timer"
    systemctl = ["systemctl", "--user"]
    if request.mode == "rollback":
        return result(
            1, err=f"{request.unit} keeps no previous install; use uninstall\n"
        )
    if request.mode == "uninstall":
        run([*systemctl, "disable", "--now", f"{label}.timer"])
        service_path.unlink(missing_ok=True)
        timer_path.unlink(missing_ok=True)
        run([*systemctl, "daemon-reload"])
        return result(0, out=f"removed {label}\n")
    if request.mode == "kickstart":
        done = run([*systemctl, "start", "--no-block", f"{label}.service"])
        return result(
            done.returncode, out=f"started {label}.service once\n", err=done.stderr
        )
    try:
        service, timer = render_state_sync(request, unit)
    except ValueError as exc:
        return result(1, err=f"{exc}\n")
    text = service + "\n" + timer
    if request.mode == "dry-run":
        return result(0, out=text, rendered=text)
    if request.mode == "status":
        current = (
            service_path.is_file()
            and timer_path.is_file()
            and service_path.read_text(encoding="utf-8") == service
            and timer_path.read_text(encoding="utf-8") == timer
        )
        active = run([*systemctl, "is-active", f"{label}.timer"]).returncode == 0
        if current and active:
            return result(0, out=f"{label}: installed, current and active\n")
        return result(
            1,
            err=f"{label}: {'text current' if current else 'text differs or missing'}, timer {'active' if active else 'not active'}\n",
        )
    unit_dir.mkdir(parents=True, exist_ok=True)
    for path, body in ((service_path, service), (timer_path, timer)):
        staged = path.with_name(f".{path.name}.staged")
        staged.write_text(body, encoding="utf-8")
        staged.chmod(0o644)
        staged.replace(path)
    for step in (
        [*systemctl, "daemon-reload"],
        [*systemctl, "enable", f"{label}.timer"],
        [*systemctl, "restart", f"{label}.timer"],
    ):
        done = run(step)
        if done.returncode:
            return result(
                done.returncode,
                out=done.stdout,
                err=f"{' '.join(step)} failed:\n{done.stderr}",
            )
    return result(
        0,
        out=f"installed {label}.timer: {unit['schedule']['description']}\n",
        rendered=text,
    )


__all__ = ["render_state_sync", "run_state_sync"]
