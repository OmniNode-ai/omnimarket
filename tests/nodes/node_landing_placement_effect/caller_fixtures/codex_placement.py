# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
from __future__ import annotations

import shlex
from collections.abc import Mapping
from typing import Any

from omnimarket.nodes.node_landing_placement_effect.handlers import (
    handler_landing_placement as landing_placement,
)

CODEX_HOSTS_ENV = "ONEX_CODEX_HOSTS"

CODEX_COLUMN = "codex"

RULING = "operator rulings 2026-10-01T01:07:53Z and 2026-10-01T03:51:23Z, OMN-20106"

PLACEMENT_RULE = "Codex runs only on the hosts the lab host table marks codex: true, plus the operator Mac"


def _table_rows(env: Mapping[str, str]) -> list[dict[str, Any]]:
    path = landing_placement.lab_table_path(env)
    if path is None:
        return []
    try:
        rows: list[dict[str, Any]] = landing_placement.parse_lab_table(
            path.read_text(encoding="utf-8")
        )
    except OSError:
        return []
    return rows


def operator_host_name(env: Mapping[str, str]) -> str:
    """Read the table's local row, using the default local row when no table resolves."""
    for row in _table_rows(env):
        if row.get("local") is True:
            return str(row["name"])
    return str(landing_placement.LOCAL_HOST["name"])


def codex_hosts(env: Mapping[str, str]) -> frozenset[str]:
    """Get the hosts that may run Codex: ``ONEX_CODEX_HOSTS`` when it names any, else the table's rows."""
    declared = {
        name.strip() for name in env.get(CODEX_HOSTS_ENV, "").split(",") if name.strip()
    }
    if declared:
        return frozenset(declared)
    names = {
        str(row["name"]) for row in _table_rows(env) if row.get(CODEX_COLUMN) is True
    }
    names.add(operator_host_name(env))
    return frozenset(names)


def host_allows_codex(host: str, env: Mapping[str, str]) -> bool:
    """Say whether ``host``, a pool host name, may run Codex."""
    return host in codex_hosts(env)


def export_line(env: Mapping[str, str]) -> str:
    """Build the shell line a launcher puts in a remote script, so the remote side reads the launcher's set."""
    return f"export {CODEX_HOSTS_ENV}={shlex.quote(','.join(sorted(codex_hosts(env))))}"
