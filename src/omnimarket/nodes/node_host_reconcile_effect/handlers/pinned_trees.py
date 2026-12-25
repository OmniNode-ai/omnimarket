# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Installed registry units that run a pinned tree instead of the canonical clone.

A unit installed from a branch keeps running that tree, so merged code never reaches
it. This reads each unit's install record and the canonical clone's history; it never
changes anything itself (OMN-22171).
"""

import html
import json
import re
import subprocess
from collections.abc import Callable, Iterable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from omnimarket.models.host_installer_registry_units import ModelRegistryUnitsRequest

_INSTALLER_PACKAGE = "omnimarket.nodes.node_host_installer_registry_units"
_PLACEHOLDER = re.compile(r"^\{(\w+)\}$")
_SYSTEMD_ENV = re.compile(r'"((?:[^"=\s]+))=([^"]*)"')
_PLIST_ENV = re.compile(r"<key>([^<]+)</key>\s*<string>([^<]*)</string>")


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


def _unescape_systemd(value: str) -> str:
    return value.replace("%%", "%")


def _rendered_environment(
    home: Path, spec: dict[str, Any], label: str
) -> dict[str, str]:
    """The environment the unit's rendered service or launchd file carries; empty when the file is absent."""
    if spec.get("platform") == "systemd":
        path = home / ".config/systemd/user" / f"{label}.service"
        pattern = _SYSTEMD_ENV
        unescape: Callable[[str], str] = _unescape_systemd
    else:
        path = home / "Library/LaunchAgents" / f"{label}.plist"
        pattern, unescape = _PLIST_ENV, html.unescape
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    return {name: unescape(value) for name, value in pattern.findall(text)}


def rerender_request(root: Path, unit: str, home: str) -> ModelRegistryUnitsRequest:
    """The install request that re-renders ``unit`` onto the canonical clone.

    Each request input the unit's contract fills an environment variable from (a ``{field}``
    placeholder of ``environment``, or a name under ``environment_inputs``) is read back from the
    unit's own rendered file, so the installer is given what the last install was given and no
    value is written here. A unit with no rendered file gets the base request and the installer
    names what it lacks.
    """
    contract = yaml.safe_load(
        resources.files(_INSTALLER_PACKAGE).joinpath("contract.yaml").read_text("utf-8")
    )
    units = contract.get("units") or {}
    spec: dict[str, Any] = units.get(unit) or {}
    # A unit that takes its environment from a donor unit declares only the differences.
    spec = {
        **spec,
        "environment": {
            **(units.get(spec.get("environment_from")) or {}).get("environment", {}),
            **(spec.get("environment") or {}),
        },
    }
    label = str(spec.get("label") or "")
    for record in (root / ".onex_state").glob(f"*/{unit}.installed.json"):
        with suppress(OSError, ValueError, AttributeError):
            recorded = json.loads(record.read_text(encoding="utf-8")).get("label")
            label = str(recorded or label)
    rendered = _rendered_environment(Path(home), spec, label) if label else {}
    fields = {
        name
        for name, field in ModelRegistryUnitsRequest.model_fields.items()
        if field.annotation is str
    } - {"home", "registry_root"}
    sources: dict[str, str] = {
        str(name): str(field)
        for name, field in (spec.get("environment_inputs") or {}).items()
    }
    for name, template in (spec.get("environment") or {}).items():
        placeholder = _PLACEHOLDER.match(str(template))
        if placeholder:
            sources.setdefault(str(name), placeholder.group(1))
    values = {
        field: rendered[name]
        for name, field in sources.items()
        if field in fields and rendered.get(name)
    }
    # An overlay root is read back as its own path override: the installer otherwise reads the lab host table, which
    # this process may not be configured for. A host-name variable is read back only when no host name is.
    named = any(values.get(f) for f in ("host_name", "ledger_host_name"))
    overrides = {
        str(name): rendered[str(name)]
        for name in spec.get("environment_path_overrides") or []
        if rendered.get(str(name))
        and (
            "{overlays_root}" in str(spec["environment"].get(name, ""))
            or ("{host_name}" in str(spec["environment"].get(name, "")) and not named)
        )
    }
    return ModelRegistryUnitsRequest(
        unit=unit,
        mode="install",
        home=home,
        registry_root=str(root),
        path_overrides=overrides,
        **values,
    )


def installer_reason(stdout: str, stderr: str) -> str:
    """The text a failed installer run gives for refusing: its result's ``stderr`` field, else the process's own."""
    try:
        reason = str(json.loads(stdout).get("stderr") or "")
    except (ValueError, AttributeError):
        reason = ""
    return " ".join((reason or stderr).split())


def downgrade_verdict(
    lines: Iterable[str], rows: Sequence[Any], missing_inputs: Sequence[str] = ()
) -> tuple[str, ...]:
    """The run's diagnostics, with an IN_SYNC verdict replaced when a pinned tree failed to re-render or an
    installed unit lacks a required input."""
    failed = [row.unit for row in rows if row.action == "rerender-failed"]
    if failed:
        verdict = (
            f"VERDICT: PINNED_TREE_NOT_RERENDERED — {len(failed)} pinned tree(s) not re-rendered: "
            + ", ".join(failed)
        )
    elif missing_inputs:
        verdict = (
            f"VERDICT: UNIT_MISSING_INPUT — {len(missing_inputs)} installed unit(s) lack a required input: "
            + ", ".join(missing_inputs)
        )
    else:
        return tuple(lines)
    return tuple(
        verdict if line.startswith("VERDICT: IN_SYNC") else line for line in lines
    )
