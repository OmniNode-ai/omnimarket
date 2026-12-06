# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""`onex stack`: read and stop the self-hosted stack that `/docker` starts (OMN-26689).

Both verbs act on the compose file shipped with this package, through the same
compose helpers the setup local-stack owner uses; nothing is typed by the user.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import click
from omnibase_infra.nodes.node_setup_local_provision_effect.handlers.handler_local_provision import (
    compose_base_command,
    run_compose,
)

COMPOSE_FILE = Path(__file__).parent / "stack" / "compose.yaml"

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
        raise click.ClickException(err or "The stack did not stop.")
    click.echo("The stack is stopped.")
