# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The required environment inputs an installed unit lacks (OMN-27963).

``--install`` refuses a unit without one of its ``required_environment_inputs``, but a unit installed before an input
became required keeps running without it and is refused only by its own next run. This read finds it earlier: the
installed unit's environment, its drop-ins and its environment file are compared with what the contract requires.
Only names leave this module; no value is returned or printed.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from omnimarket.nodes.node_host_installer_registry_units.handlers.installed_inputs import (
    unit_environment,
)

_NODE_PACKAGE = "omnimarket.nodes.node_host_installer_registry_units"
_ENV_FILE_LINE = re.compile(r"""(?m)^\s*(?:export\s+)?([A-Za-z_]\w*)=["']?[^\s"']""")


def missing_required_inputs(
    home: Path, spec: Mapping[str, Any], label: str
) -> tuple[str, ...]:
    """The required names the installed unit ``label`` does not carry; empty when it is not installed here."""
    required = [str(name) for name in spec.get("required_environment_inputs") or []]
    units = home / ".config/systemd/user"
    installed = [
        path
        for path in (
            units / f"{label}.service",
            home / "Library/LaunchAgents" / f"{label}.plist",
        )
        if path.is_file()
    ]
    if not required or not installed:
        return ()
    held: set[str] = set()
    for path in (*installed, *sorted((units / f"{label}.service.d").glob("*.conf"))):
        held |= {
            name for name, value in unit_environment(path).items() if value.strip()
        }
    if spec.get("environment_file"):
        try:
            text = (home / str(spec["environment_file"])).read_text(encoding="utf-8")
        except OSError:
            text = ""
        held |= set(_ENV_FILE_LINE.findall(text))
    return tuple(name for name in required if name not in held)


def units_missing_inputs(root: Path, home: Path) -> list[tuple[str, tuple[str, ...]]]:
    """(unit, missing names) for every install record under ``<root>/.onex_state`` whose unit lacks an input."""
    units = (
        yaml.safe_load(
            resources.files(_NODE_PACKAGE)
            .joinpath("contract.yaml")
            .read_text(encoding="utf-8")
        ).get("units")
        or {}
    )
    found: list[tuple[str, tuple[str, ...]]] = []
    for record in sorted((root / ".onex_state").glob("*/*.installed.json")):
        unit = record.name.removesuffix(".installed.json")
        spec = units.get(unit)
        if spec is None:
            continue
        try:
            label = str(
                json.loads(record.read_text(encoding="utf-8")).get("label")
                or spec["label"]
            )
        except (OSError, ValueError, AttributeError, KeyError):
            continue
        missing = missing_required_inputs(home, spec, label)
        if missing:
            found.append((unit, missing))
    return found
