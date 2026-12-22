# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Installed registry units that run a pinned tree instead of the canonical clone.

A unit installed from a branch keeps running that tree, so merged code never reaches
it. This reads each unit's install record; it never changes anything itself.
"""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path


@dataclass(frozen=True)
class PinnedTree:
    unit: str
    project: Path
    held: bool
    expires_at: datetime | None
    readable: bool


def _expiry(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def pinned_trees(root: Path) -> list[PinnedTree]:
    """Every install record under ``<root>/.onex_state`` whose project is not the canonical clone."""
    trees: list[PinnedTree] = []
    for record in sorted((root / ".onex_state").glob("*/*.installed.json")):
        unit = record.name.removesuffix(".installed.json")
        try:
            data = json.loads(record.read_text(encoding="utf-8"))
            project = Path(str(data["project"]))
            if data.get("project_is_canonical", True) or (
                project.resolve() == (root / "omnimarket").resolve()
            ):
                continue
            install = data.get("branch_install") or {}
            trees.append(
                PinnedTree(
                    unit=str(data.get("unit") or unit),
                    project=project,
                    held=bool(data.get("held")),
                    expires_at=_expiry(install.get("expires_at")),
                    readable=True,
                )
            )
        except (OSError, ValueError, KeyError, AttributeError, TypeError):
            trees.append(PinnedTree(unit, record, False, None, False))
    return trees


def decide(
    tree: PinnedTree,
    *,
    dirty: bool,
    now: datetime,
    repair: bool,
    rendered: bool,
    merged: bool = False,
) -> str:
    """The action for one tree: held, dirty and unexpired trees change nothing.

    An expiry protects a branch only until it merges.
    """
    if not tree.readable:
        return "unreadable"
    if tree.held:
        return "held"
    if not merged and tree.expires_at is not None and tree.expires_at > now:
        return "unexpired"
    if dirty:
        return "dirty"
    if not repair:
        return "stale"
    return "rerendered" if rendered else "rerender-failed"
