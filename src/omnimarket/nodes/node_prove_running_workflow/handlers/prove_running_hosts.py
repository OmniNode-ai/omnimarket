# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Assign selected changes to hosts."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable

from omnimarket.nodes.node_prove_running_workflow.models import (
    ModelProveRunningChange,
    ModelProveRunningHostGroup,
)


def group_by_host(
    changes: Iterable[ModelProveRunningChange],
    hosts: tuple[str, ...],
    default_host: str,
) -> tuple[ModelProveRunningHostGroup, ...]:
    """Group by host name, preserving the original order of changes on each host."""
    patterns = tuple(
        (host, re.compile(rf"\b{re.escape(host)}\b", re.IGNORECASE)) for host in hosts
    )
    groups: dict[str, list[ModelProveRunningChange]] = defaultdict(list)
    for change in changes:
        host = next(
            (host for host, pattern in patterns if pattern.search(change.target)),
            default_host,
        )
        groups[host].append(change.model_copy(update={"target": host}))
    return tuple(
        ModelProveRunningHostGroup(host=host, changes=tuple(changes_of_host))
        for host, changes_of_host in sorted(groups.items())
    )
