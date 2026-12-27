# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Install the agent wake and turn units on an agent host (OMN-28238).

An agent host holds no registry clone, so the wheel and the pinned requirements are built here, copied over ssh
and applied there with sudo by a generated script. The script copies every file it replaces, and the virtual
environment, into ``<wake>/previous/<time>`` first; ``--rollback`` puts the last such copy back.
"""

from __future__ import annotations

import shlex
import subprocess
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import yaml
from pydantic import ValidationError

from omnimarket.nodes.node_host_installer_registry_units.handlers import (
    agent_wake_instance as instance,
)
from omnimarket.nodes.node_host_installer_registry_units.models.model_agent_wake_install import (
    ModelAgentTurnUnit,
    ModelAgentWakeHost,
    ModelAgentWakeHosts,
)
from omnimarket.nodes.node_host_installer_registry_units.models.model_registry_units import (
    ModelRegistryUnitsRequest,
    ModelRegistryUnitsResult,
)

Runner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]

_MODES = ("dry-run", "install", "status", "rollback")


def load_host(path: str, host_name: str) -> ModelAgentWakeHost:
    if not path or not host_name:
        raise ValueError("set --agent-hosts-file and --host-name")
    try:
        document = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        table = ModelAgentWakeHosts.model_validate(document)
    except (yaml.YAMLError, ValidationError) as exc:
        raise ValueError(f"{path} is not an agent hosts file: {exc}") from None
    host = table.hosts.get(host_name)
    if host is None:
        raise ValueError(f"{path} does not list the host {host_name}")
    if not host.wakers and not host.turns:
        raise ValueError(f"{host_name} declares no waker and no turn")
    return host


def _fill_turn(template: str, turn: ModelAgentTurnUnit, agent: str) -> str:
    for key, value in (
        ("@AGENT@", agent),
        ("@USER@", turn.user),
        ("@HOME@", turn.home),
        ("@LISTEN@", turn.listen),
        ("@ACCESS@", "\n".join(turn.access)),
        ("@TURN@", turn.turn),
    ):
        template = template.replace(key, value)
    return template


def render_files(
    host: ModelAgentWakeHost, templates: Path, unit: dict[str, Any], revision: str = ""
) -> dict[str, str]:
    """Files for install or comparison. Isolated installs write only the drop-in."""
    units, wake = str(unit["unit_directory"]), str(unit["wake_directory"])

    def template(name: str) -> str:
        return (templates / name).read_text(encoding="utf-8")

    files: dict[str, str] = {}
    for agent, turn in host.turns.items():
        files[f"{units}/onex-{agent}-turn.socket"] = _fill_turn(
            template("onex-agent-turn.socket"), turn, agent
        )
        files[f"{units}/onex-{agent}-turn@.service"] = _fill_turn(
            template("onex-agent-turn@.service"), turn, agent
        )
    if host.wakers:
        files[f"{units}/onex-agent-wake@.service"] = template(
            "onex-agent-wake@.service"
        )
    for agent, settings in host.wakers.items():
        files[f"{wake}/{agent}.yaml"] = yaml.safe_dump(settings, sort_keys=False)
    if host.isolate_waker:
        target, pin = instance.instance_pin(
            host, unit, files[f"{units}/onex-agent-wake@.service"], revision
        )
        files[target] = pin
    return files


def services(host: ModelAgentWakeHost) -> list[str]:
    """The units that run after the install, sockets first so a waker finds its turn."""
    return [f"onex-{agent}-turn.socket" for agent in host.turns] + [
        f"onex-agent-wake@{agent}.service" for agent in host.wakers
    ]


def apply_script(
    host: ModelAgentWakeHost,
    files: dict[str, str],
    unit: dict[str, Any],
    revision: str,
) -> str:
    """The script that runs as root on the host, from the directory holding the payload."""
    if host.isolate_waker:
        return instance.instance_apply(host, unit, files, revision)
    quote = shlex.quote
    wake = str(unit["wake_directory"])
    venv = f"{wake}/venv-{revision[:12]}"
    lines = [
        "#!/bin/sh",
        "set -eu",
        "umask 022",
        'S=$(cd "$(dirname "$0")" && pwd)',
        f"W={quote(wake)}",
        'K="$W/previous/$(date -u +%Y%m%dT%H%M%SZ)"',
        'mkdir -p "$K/files"',
    ]
    # The new environment is built and imported before anything the running units use changes.
    lines += [
        f"V={quote(venv)}",
        'if [ ! -x "$V/bin/python" ]; then',
        f'  {quote(host.uv)} venv --python {quote(host.python)} "$V"',
        f'  {quote(host.uv)} pip install --link-mode copy --python "$V/bin/python" -r "$S/requirements.txt" "$S"/*.whl',
        "fi",
        f'"$V/bin/python" -I -c {quote("import " + str(unit["smoke_import"]))}',
    ]
    for index, target in enumerate(files):
        t = quote(target)
        lines.append(
            f'if [ -e {t} ]; then cp -a {t} "$K/files/{index}"; echo {index} {t} >> "$K/manifest"; '
            f'else echo - {t} >> "$K/manifest"; fi'
        )
    lines += [
        'if [ -L "$W/venv" ]; then readlink "$W/venv" > "$K/venv-link"; rm "$W/venv"',
        'elif [ -d "$W/venv" ]; then mv "$W/venv" "$K/venv"; fi',
        'ln -s "$V" "$W/venv"',
        'echo "$K" > "$W/previous/latest"',
    ]
    for index, target in enumerate(files):
        lines.append(f'install -m 0644 "$S/files/{index}" {quote(target)}')
    lines += [f'echo {quote(revision)} > "$W/BUILD"', "systemctl daemon-reload"]
    names = " ".join(quote(name) for name in services(host))
    lines += [
        f"systemctl enable {names}",
        f"systemctl restart {names}",
        f"sleep {int(unit['settle_seconds'])}",
        f"systemctl is-active {names} || {{ echo 'a unit is not active; run --rollback' >&2; exit 1; }}",
    ]
    return "\n".join(lines) + "\n"


def rollback_script(host: ModelAgentWakeHost, unit: dict[str, Any]) -> str:
    """Put back what the last install replaced; a file it added is removed."""
    if host.isolate_waker:
        return instance.instance_rollback(host, unit)
    names = " ".join(shlex.quote(name) for name in services(host))
    return "\n".join(
        [
            "set -eu",
            f"W={shlex.quote(str(unit['wake_directory']))}",
            'K=$(cat "$W/previous/latest")',
            "while read -r i t; do",
            '  if [ "$i" = - ]; then rm -f "$t"; else cp -a "$K/files/$i" "$t"; fi',
            'done < "$K/manifest"',
            'if [ -f "$K/venv-link" ]; then ln -sfn "$(cat "$K/venv-link")" "$W/venv"',
            'elif [ -d "$K/venv" ]; then rm "$W/venv"; mv "$K/venv" "$W/venv"; fi',
            "systemctl daemon-reload",
            f"systemctl try-restart {names}",
            'echo "restored $K"',
        ]
    )


def run_agent_wake(
    request: ModelRegistryUnitsRequest,
    unit: dict[str, Any],
    *,
    run: Runner,
    project: Path,
) -> ModelRegistryUnitsResult:
    """One request on the ``agent_wake_units`` unit."""
    revision = ""
    rendered = ""

    def result(code: int = 0, out: str = "", err: str = "") -> ModelRegistryUnitsResult:
        return ModelRegistryUnitsResult(
            unit=request.unit,
            mode=request.mode,
            status="failure" if code else "success",
            exit_code=code,
            stdout=out,
            stderr=err,
            rendered=rendered,
            project=str(project),
            revision=revision,
        )

    def checked(argv: list[str]) -> str:
        done = run(argv)
        if done.returncode:
            raise ValueError(
                f"{' '.join(argv[:2])} exited {done.returncode}: {done.stderr or done.stdout}"
            )
        return done.stdout

    if request.mode not in _MODES:
        return result(
            1,
            err=f"{request.unit} has no mode {request.mode!r}; it runs {', '.join(_MODES)}\n",
        )
    host = load_host(request.agent_hosts_file, request.host_name)
    options = [str(part) for part in unit["ssh_options"]]
    ssh = ["ssh", *options]
    staging = str(unit["staging_directory"])  # relative to the ssh login's home
    if request.mode == "rollback":
        undo = shlex.quote(rollback_script(host, unit))
        return result(out=checked([*ssh, host.ssh, f"sudo -n sh -c {undo}"]))

    revision = checked(["git", "-C", str(project), "rev-parse", "HEAD"]).strip()
    if host.isolate_waker and request.mode == "status" and request.expected_revision:
        revision = request.expected_revision
    if request.expected_revision and revision != request.expected_revision:
        raise ValueError(
            f"{project} is at {revision}, not the expected {request.expected_revision}"
        )
    files = render_files(host, project / str(unit["source_directory"]), unit, revision)
    script = apply_script(host, files, unit, revision)
    rendered = "".join(f"# {path}\n{text}\n" for path, text in files.items())

    if request.mode == "dry-run":
        return result(
            out=f"dry-run: would install {revision} on {request.host_name}; nothing was written\n{script}"
        )
    if request.mode == "status":
        drift = []
        for path, text in files.items():
            done = run([*ssh, host.ssh, f"cat {shlex.quote(path)}"])
            state = "IN SYNC" if done.stdout == text else "DIFFERS FROM RENDER"
            drift.append(f"UNIT TEXT {path}: {'ABSENT' if done.returncode else state}")
        command = (
            instance.instance_status(host, unit, revision)
            if host.isolate_waker
            else f"cat {shlex.quote(str(unit['wake_directory']))}/BUILD"
        )
        build = run([*ssh, host.ssh, command])
        active = run(
            [*ssh, host.ssh, "systemctl is-active " + " ".join(services(host))]
        )
        bad = active.returncode or any(not line.endswith("IN SYNC") for line in drift)
        if host.isolate_waker and (
            build.returncode or build.stdout.strip() != revision
        ):
            bad = True
        return result(
            1 if bad else 0,
            out="\n".join(drift)
            + f"\nBUILD {build.stdout.strip()} (project {revision})\n"
            + "ACTIVE "
            + " ".join(active.stdout.split())
            + "\n",
        )

    if checked(["git", "-C", str(project), "status", "--porcelain"]).strip():
        raise ValueError(f"{project} has uncommitted changes")
    with TemporaryDirectory(prefix="agent-wake-") as scratch:
        suffix = f"-{next(iter(host.wakers))}" if host.isolate_waker else ""
        payload = Path(scratch) / f"onex-agent-wake-{revision[:12]}{suffix}"
        (payload / "files").mkdir(parents=True)
        for index, text in enumerate(files.values()):
            (payload / "files" / str(index)).write_text(text, encoding="utf-8")
        (payload / "apply.sh").write_text(script, encoding="utf-8")
        checked(["uv", "build", "--wheel", "--out-dir", str(payload), str(project)])
        checked(
            [
                "uv", "export", "--frozen", "--no-dev", "--no-emit-project", "--no-hashes",
                "--project", str(project), "--output-file", str(payload / "requirements.txt"),
            ]
        )  # fmt: skip
        # In the login's own home, never /tmp: the script runs as root and no agent account may touch it.
        staged = f"{staging}/{payload.name}"
        checked([*ssh, host.ssh, f"mkdir -p -m 0700 {staging} && rm -rf {staged}"])
        checked(["scp", "-q", "-r", *options, str(payload), f"{host.ssh}:{staged}"])
        out = checked([*ssh, host.ssh, f"sudo -n sh {staged}/apply.sh"])
    return result(out=f"installed {revision} on {request.host_name}\n{out}")
