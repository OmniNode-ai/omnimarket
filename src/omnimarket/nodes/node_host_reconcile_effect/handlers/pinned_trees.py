# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Installed registry units that run a pinned tree instead of the canonical clone.

A unit installed from a branch keeps running that tree, so merged code never reaches
it. This reads each unit's install record; it never changes anything itself.
"""

import html
import json
import re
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
    tree: PinnedTree, *, dirty: bool, now: datetime, repair: bool, rendered: bool
) -> str:
    """The action for one tree: held, dirty and unexpired trees change nothing."""
    if not tree.readable:
        return "unreadable"
    if tree.held:
        return "held"
    if tree.expires_at is not None and tree.expires_at > now:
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
    # A variable the installer fills from a host name it was not given is read back as its own path override.
    named = any(values.get(f) for f in ("host_name", "ledger_host_name"))
    overrides = {
        str(name): rendered[str(name)]
        for name in spec.get("environment_path_overrides") or []
        if rendered.get(str(name))
        and (
            "{host_name}" in str(spec["environment"].get(name, ""))
            or (
                "{overlays_root}" in str(spec["environment"].get(name, ""))
                and not named
            )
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


def downgrade_verdict(lines: Iterable[str], rows: Sequence[Any]) -> tuple[str, ...]:
    """The run's diagnostics, with an IN_SYNC verdict replaced when a pinned tree failed to re-render."""
    failed = [row.unit for row in rows if row.action == "rerender-failed"]
    if not failed:
        return tuple(lines)
    return tuple(
        f"VERDICT: PINNED_TREE_NOT_RERENDERED — {len(failed)} pinned tree(s) not re-rendered: "
        + ", ".join(failed)
        if line.startswith("VERDICT: IN_SYNC")
        else line
        for line in lines
    )
