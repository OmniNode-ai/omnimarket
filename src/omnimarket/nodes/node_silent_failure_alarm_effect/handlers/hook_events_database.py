# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Fill the hook-event database read from the deployment's declaration, at each tick (OMN-19513).

The configuration's command holds :data:`DECLARED_PSQL` where the psql invocation goes, and names the
declaration file the other hook-event readers read their database from. A database move then changes
that one record: nothing installed holds a second copy of the address.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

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
