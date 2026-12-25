# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the newest hook event of each pool host from the database the deployment declares (OMN-19513).

The configuration's command holds :data:`DECLARED_PSQL` where the psql invocation goes, and names the
declaration file the other hook-event readers read their database from. A database move then changes
that one record: nothing installed holds a second copy of the address.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path

import yaml

from omnimarket.nodes.node_silent_failure_alarm_compute import host_id

from .alarm_io import one_line

DECLARED_PSQL = "@hook_events_psql@"

_NAME = r"^[A-Za-z0-9_][A-Za-z0-9_-]*$"
# Every value is spliced into the remote shell command, so each is plain or the read is refused.
_PLAIN = {
    "hook_events_kubectl": re.compile(r"^[\w./-]+( [\w./=-]+)*$"),
    "hook_events_namespace": re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$"),
    "hook_events_postgres_selector": re.compile(r"^[\w./=,-]+$"),
    "hook_events_database": re.compile(_NAME),
    "db_user": re.compile(_NAME),
}


def _declared_psql(path: Path) -> tuple[str, str]:
    """(the psql invocation the declaration names, why it could not be built)."""
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        return "", f"{path} could not be read: {type(exc).__name__}"
    if not isinstance(document, dict):
        return "", f"{path} is not a mapping"
    if document.get("hook_events_runtime") != "kubernetes":
        return "", f"{path}: hook_events_runtime is not kubernetes"
    bad = [
        key
        for key, plain in _PLAIN.items()
        if not plain.match(str(document.get(key) or ""))
    ]
    if bad:
        return "", f"{path}: {', '.join(bad)} missing or not plain"
    kubectl = (
        f"{document['hook_events_kubectl']} -n {document['hook_events_namespace']}"
    )
    pod = (
        f"$({kubectl} get pod -l {document['hook_events_postgres_selector']}"
        " --field-selector=status.phase=Running -o name | head -n 1)"
    )
    return (
        f"{kubectl} exec {pod} -- psql -U {document['db_user']} "
        f"-d {document['hook_events_database']}",
        "",
    )


def resolve_hook_events_command(
    command: tuple[str, ...], declaration: Path | None
) -> tuple[tuple[str, ...], str]:
    """``command`` with the declared psql filled in, and why it could not be ('' when it was).

    A command without the marker is returned as it is.
    """
    if not any(DECLARED_PSQL in part for part in command):
        return command, ""
    if declaration is None:
        return command, "the command needs hook_events_database_file, which is not set"
    psql, problem = _declared_psql(declaration)
    if problem:
        return command, problem
    return tuple(part.replace(DECLARED_PSQL, psql) for part in command), ""


def read_newest_hook_events(
    command: tuple[str, ...],
    declaration: Path | None,
    timeout_seconds: int,
    host_aliases: Mapping[str, str | Sequence[str]],
) -> tuple[dict[str, datetime], str]:
    """The newest hook event of each declared host, and why they could not be read ('' when read)."""
    command, problem = resolve_hook_events_command(command, declaration)
    if problem:
        return {}, problem
    try:
        done = subprocess.run(
            list(command),
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout_seconds,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {}, one_line(exc, "the command could not run")
    if done.returncode != 0:
        tail = one_line(done.stderr.strip()[-200:], "no stderr")
        return {}, f"the command exited {done.returncode}: {tail}"
    newest: dict[str, datetime] = {}
    for line in done.stdout.splitlines():
        if not line.strip():
            continue
        name, _, text = line.partition("|")
        try:
            at = datetime.fromisoformat(text.strip())
        except ValueError:
            return {}, f"unparseable line {one_line(line, 'empty')[:80]!r}"
        if at.tzinfo is None:
            return {}, f"stamp without a zone in line {one_line(line, 'empty')[:80]!r}"
        host = host_id(name, host_aliases)
        if host is not None:
            newest[host] = max(newest.get(host, at), at)
    return newest, ""
