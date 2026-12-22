# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Installed registry units that run a pinned tree instead of the canonical clone.

A unit installed from a branch keeps running that tree, so merged code never reaches
it. This reads each unit's install record and the canonical clone's history; it never
changes anything itself (OMN-22171).
"""

import json
import subprocess
from collections.abc import Callable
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
    # False when the record names a unit whose scheduler file is gone: the unit was removed.
    installed: bool = True


Git = Callable[..., "subprocess.CompletedProcess[str]"]

# How far back a squash merge is looked for by patch id, and how many lacked changes a drift line names.
_PATCH_ID_WINDOW = 300
_DRIFT_NAMED = 5


@dataclass(frozen=True)
class BranchFacts:
    """What the canonical clone says about a tree's revision. ``merged`` is None when it cannot tell."""

    merged: bool | None
    lacks: tuple[str, ...]


def branch_facts(git: Git, revision: str, upstream: str) -> BranchFacts | None:
    """Whether ``revision``'s change is in ``upstream``, and the upstream changes the revision lacks.

    ``git`` runs in the canonical clone. A squash merge leaves no ancestry, so the change is merged when merging
    the revision into ``upstream`` changes nothing, or, where a later edit of the same lines makes that conflict,
    when one upstream commit has the patch id of the branch's whole diff. None when the clone lacks the revision.
    """
    if git("cat-file", "-e", f"{revision}^{{commit}}").returncode:
        return None
    log = git("log", "--format=%s", f"{revision}..{upstream}")
    if log.returncode:
        return None
    return BranchFacts(
        _is_merged(git, revision, upstream), tuple(log.stdout.splitlines())
    )


def _is_merged(git: Git, revision: str, upstream: str) -> bool | None:
    if git("merge-base", "--is-ancestor", revision, upstream).returncode == 0:
        return True
    tree = git("rev-parse", f"{upstream}^{{tree}}")
    combined = git("merge-tree", "--write-tree", upstream, revision)
    if tree.returncode:
        return None
    if combined.returncode == 0 and combined.stdout.split()[:1] == tree.stdout.split():
        return True
    base = git("merge-base", revision, upstream)
    if base.returncode:
        return None
    start = base.stdout.strip()
    diff = git("diff", start, revision)
    history = git(
        "log", "-p", "--no-merges", f"-n{_PATCH_ID_WINDOW}", f"{start}..{upstream}"
    )
    if diff.returncode or history.returncode or not diff.stdout:
        return None
    wanted = git("patch-id", "--stable", input_text=diff.stdout)
    present = git("patch-id", "--stable", input_text=history.stdout)
    if wanted.returncode or present.returncode or not wanted.stdout.split():
        return None
    patch = wanted.stdout.split()[0]
    return any(line.split()[0] == patch for line in present.stdout.splitlines())


def drift_line(
    tree: PinnedTree, revision: str, facts: BranchFacts | None, action: str
) -> str:
    """One line naming the unit, its checkout and the merged changes it lacks."""
    if facts is None:
        merged, lacks = "unknown", "lacks unknown merged changes"
    else:
        merged = {True: "yes", False: "no", None: "unknown"}[facts.merged]
        lacks = f"lacks {len(facts.lacks)} merged change(s)"
        if facts.lacks:
            lacks += ": " + "; ".join(facts.lacks[:_DRIFT_NAMED])
            if len(facts.lacks) > _DRIFT_NAMED:
                lacks += f" (+{len(facts.lacks) - _DRIFT_NAMED} more)"
    return (
        f"drift: unit={tree.unit} checkout={tree.project} revision={revision[:12] or 'unreadable'} "
        f"branch_merged={merged} action={action} {lacks}"
    )


def _unit_installed(label: object, home: str | None) -> bool:
    """Whether the recorded unit still has its systemd service or launchd agent file.

    An install record outlives a removed unit, and a re-render would install and start it again.
    A record that names no label, or a run with no home, is taken as installed.
    """
    if not isinstance(label, str) or not label or not home:
        return True
    return (Path(home) / ".config/systemd/user" / f"{label}.service").is_file() or (
        Path(home) / "Library/LaunchAgents" / f"{label}.plist"
    ).is_file()


def _expiry(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def pinned_trees(root: Path, home: str | None = None) -> list[PinnedTree]:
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
                    installed=_unit_installed(data.get("label"), home),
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
    """The action for one tree: removed, held, dirty and unexpired units change nothing.

    The expiry protects only a branch that has not merged: a merged branch returns at once.
    """
    if not tree.readable:
        return "unreadable"
    if not tree.installed:
        return "not-installed"
    if tree.held:
        return "held"
    if not merged and tree.expires_at is not None and tree.expires_at > now:
        return "unexpired"
    if dirty:
        return "dirty"
    if not repair:
        return "stale"
    return "rerendered" if rendered else "rerender-failed"
