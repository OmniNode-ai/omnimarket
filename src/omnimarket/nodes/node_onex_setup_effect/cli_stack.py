# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""`onex stack`: read and stop the self-hosted stack that `/docker` starts (OMN-26689).

Both verbs act on the compose file shipped with this package, through the same
compose helpers the setup local-stack owner uses; nothing is typed by the user.
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime
from pathlib import Path

import click
from omnibase_infra.nodes.node_setup_local_provision_effect.handlers.handler_local_provision import (
    compose_base_command,
    run_compose,
)
from rich.cells import cell_len

from omnimarket.handlers import cli_failure
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)

COMPOSE_FILE = Path(__file__).parent / "stack" / "compose.yaml"

#: One line of docker compose's start output about a container.
_CONTAINER_LINE = re.compile(r"^\s*Container\s+(\S+)\s+(\S+)\s*$")
_PROJECT_PREFIX = re.compile(r"^onex(?:[-_]self[-_]hosted)?[-_]")
_REPLICA_SUFFIX = re.compile(r"[-_]\d+$")


def _service_name(container: str) -> str:
    """A container's plain name: the design's name for a service it knows, else
    its own name cleaned of the project prefix and replica number."""
    base = _PROJECT_PREFIX.sub("", _REPLICA_SUFFIX.sub("", container))
    for key, plain in tui_design().docker.names.items():
        if base == key or base.endswith(f"-{key}"):
            return plain
    words = base.replace("-", " ").replace("_", " ").strip()
    return words[:1].upper() + words[1:] if words else container


def _state_word(word: str) -> str:
    lowered = word.lower()
    return tui_design().words.get(f"docker_state_{lowered}", lowered)


#: Why a start failed, by what docker said, and the words that say it plainly.
_PORT_TAKEN = re.compile(r"port is already allocated|address already in use", re.I)
_PORT_NUMBER = re.compile(
    r"(?:\d{1,3}(?:\.\d{1,3}){3}|\[?::\]?|localhost)?:(\d{2,5})\b"
)
_CAUSES = (
    (re.compile(r"no space left on device", re.I), "docker_cause_disk"),
    (re.compile(r"toomanyrequests|pull rate limit", re.I), "docker_cause_limit"),
    (
        re.compile(
            r"manifest unknown|pull access denied|repository does not exist", re.I
        ),
        "docker_cause_image",
    ),
    (
        re.compile(
            r"TLS handshake timeout|i/o timeout|no such host|"
            r"temporary failure in name resolution|network is unreachable",
            re.I,
        ),
        "docker_cause_network",
    ),
    (re.compile(r"is already in use by container", re.I), "docker_cause_conflict"),
)


def start_cause(log: str) -> str | None:
    """Why a start failed, as one plain onex sentence with its fix, when docker
    said a cause onex knows; None otherwise. Docker's own text is never kept."""
    for line in log.splitlines():
        taken = _PORT_TAKEN.search(line)
        if taken:
            port = _PORT_NUMBER.search(line[: taken.start()])
            if port:
                return (
                    tui_design().words["docker_cause_port"].format(port=port.group(1))
                )
            return tui_design().words["docker_cause_port_any"]
    for pattern, key in _CAUSES:
        if pattern.search(log):
            return tui_design().words[key]
    return None


def plain_start_lines(log: str, fallback: str = "") -> list[str]:
    """The last start in onex's words. A failure with a known cause is that one
    sentence and its fix; otherwise one plain line per service ("Database
    running", "Database  did not start"), the state columns aligned. Docker's
    other lines are never shown: with no service line, ``fallback`` (onex's
    own sentence for the start) is; with no fallback, the log is taken to be
    onex's own words."""
    cause = start_cause(log)
    if cause:
        return [cause]
    states: dict[str, str] = {}
    for line in log.splitlines():
        found = _CONTAINER_LINE.match(line)
        if found:
            states[_service_name(found.group(1))] = _state_word(found.group(2))
    if not states:
        if fallback:
            return [fallback]
        return [line.strip() for line in log.splitlines() if line.strip()]
    width = max(cell_len(name) for name in states)
    return [
        f"{name}{' ' * (width - cell_len(name))}  {state}"
        for name, state in states.items()
    ]


#: Docker's own lines kept on the "Last start log" screen (OMN-26620, A23).
LOG_SCREEN_LINES = 200


def log_screen_parts(log: str, note: str = "") -> tuple[list[str], list[str], int]:
    """The "Last start log" screen in two parts: onex's own summary of the
    last start (``plain_start_lines``), then docker's own lines, the last
    ``LOG_SCREEN_LINES`` of them, and how many it printed in all. When the log
    is onex's own sentence (docker printed nothing), there are no docker lines.
    """
    summary = plain_start_lines(log, note)
    if note and log.strip() == note.strip():
        return summary, [], 0
    raw = [line.rstrip() for line in log.splitlines() if line.strip()]
    return summary, raw[-LOG_SCREEN_LINES:], len(raw)


_STARTING = {"created", "restarting", "starting"}
_EXITED = {"exited", "dead", "removing"}
_PROBLEM_WORDS = {
    "unavailable": "Docker is not running or not installed.",
    "permission": "Docker refused access. Check your permission to use Docker.",
    "unreadable": "The stack could not be read. Run docker compose version to check Docker.",
}


def _state(row: dict[str, object]) -> str:
    """One word per service: running, starting, exited, or compose's own word."""
    state = str(row.get("State", "")).lower()
    health = str(row.get("Health", "")).lower()
    if state == "running" and health in {"starting", "unhealthy"}:
        return health
    if state in _STARTING:
        return "starting"
    if state in _EXITED:
        return "exited"
    return state or "unknown"


def _rows(text: str) -> list[dict[str, object]]:
    """`docker compose ps --format json` prints one object per line, or one array."""
    try:
        document = json.loads(text)
        found = document if isinstance(document, list) else [document]
    except json.JSONDecodeError:
        found = []
        for line in text.splitlines():
            try:
                found.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return [row for row in found if isinstance(row, dict)]


def _created_at(row: dict[str, object]) -> datetime | None:
    """The container creation time from a compose ps row, or None when it gives none."""
    stamp = row.get("Created")
    if isinstance(stamp, int) and not isinstance(stamp, bool) and stamp > 0:
        return datetime.fromtimestamp(stamp, UTC)
    text = row.get("CreatedAt")
    if isinstance(text, str):
        try:
            return datetime.strptime(text[:25], "%Y-%m-%d %H:%M:%S %z")
        except ValueError:
            return None
    return None


def engine_problem(code: int, error: str) -> str | None:
    """Distinguish an unreachable engine from denied access and project errors."""
    message = error.lower()
    if "permission denied" in message or "access is denied" in message:
        return "permission"
    if code == 127 or any(
        phrase in message
        for phrase in (
            "cannot connect to the docker daemon",
            "is the docker daemon running",
            "daemon is not running",
            "docker: command not found",
            "docker not found",
        )
    ):
        return "unavailable"
    if "dial tcp" in message and "connection refused" in message:
        return "unavailable"
    if any(
        endpoint in message
        for endpoint in ("docker.sock", "dockerdesktop", "docker_engine")
    ) and any(
        failure in message
        for failure in ("connection refused", "no such file", "cannot find the file")
    ):
        return "unavailable"
    return None


async def start_stack() -> tuple[int, str, str]:
    """Start the same compose project as status and stop. Return code, stderr and stdout."""
    return await run_compose([*compose_base_command(COMPOSE_FILE, None), "up", "-d"])


@click.group("stack", help="The self-hosted stack that /docker starts.")
@click.pass_context
def stack_group(ctx: click.Context) -> None:
    """Read or stop the self-hosted stack."""
    ctx.ensure_object(dict)


@stack_group.command("status")
@click.option("--json", "json_output", is_flag=True, help="Print JSON.")
def status_command(json_output: bool) -> None:
    """Each service's state in the self-hosted stack."""
    code, err, out = asyncio.run(
        run_compose(
            [
                *compose_base_command(COMPOSE_FILE, None),
                "ps",
                "--all",
                "--format",
                "json",
            ]
        )
    )
    rows = _rows(out) if code == 0 else []
    services = [
        {"name": str(row.get("Service") or row.get("Name")), "state": _state(row)}
        for row in rows
    ]
    if json_output:
        report: dict[str, object] = {"stack": services}
        if code:
            report["problem"] = engine_problem(code, err) or "unreadable"
        else:
            # Compose ps has no start time; the container's creation time it
            # reports is the honest stand-in (a compose up creates and starts together).
            created = [
                moment
                for row in rows
                if row.get("State") == "running"
                for moment in [_created_at(row)]
                if moment is not None
            ]
            if created:
                report["started_at"] = min(created).isoformat()
        click.echo(json.dumps(report))
        return
    for service in services:
        click.echo(f"{service['name']}  {service['state']}")
    # OMN-26620 AC57: nothing to list is said, never an empty answer.
    if code:
        click.echo(_PROBLEM_WORDS[engine_problem(code, err) or "unreadable"])
    elif not services:
        click.echo(
            "The self-hosted stack has no services yet. Start it from /docker in onex."
        )


@stack_group.command("stop")
def stop_command() -> None:
    """Stop the stack; its data volumes are kept."""
    code, err, _ = asyncio.run(
        run_compose([*compose_base_command(COMPOSE_FILE, None), "down"])
    )
    if code:
        cli_failure.fail("stack_stop_failed", command="onex stack stop", detail=err)
    click.echo("The stack is stopped.")
