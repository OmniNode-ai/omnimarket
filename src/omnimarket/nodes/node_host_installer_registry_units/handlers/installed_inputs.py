# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The install inputs the unit already installed on this host was rendered with (OMN-22171).

The host reconcile re-renders a unit naming only the unit, so without these the installer refuses every unit whose
environment holds a placeholder. Each value is read back from the installed unit through the unit's own declared
templates, so a new variable needs no code here. When the installed unit names no marketplace root, that root comes
from the host's Claude marketplace record.
"""

from __future__ import annotations

import json
import plistlib
import re
import shlex
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from xml.parsers.expat import ExpatError

from omnimarket.nodes.node_host_installer_registry_units.models.model_registry_units import (
    ModelRegistryUnitsRequest,
)

# The request fields a unit's environment templates may hold and the installer can be given again.
_RECOVERED = ("host_name", "marketplace_root", "plans_path", "workspace_config_root")
# The variables an installed unit names its host with. The host is a fact of the host, not of one unit.
_HOST_VARIABLES = ("ONEX_LEDGER_HOST_NAME", "LAB_WORK_HOST_NAME")


def unit_environment(path: Path) -> dict[str, str]:
    """The environment an installed systemd service or launchd agent carries; empty when unreadable."""
    try:
        if path.suffix == ".plist":
            loaded = plistlib.loads(path.read_bytes())
            return {
                str(k): str(v)
                for k, v in loaded.get("EnvironmentVariables", {}).items()
            }
        found: dict[str, str] = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("Environment="):
                for pair in shlex.split(line.removeprefix("Environment=")):
                    name, _, value = pair.partition("=")
                    found[name] = value
        return found
    except (
        OSError,
        ValueError,
        AttributeError,
        plistlib.InvalidFileException,
        ExpatError,
    ):
        return {}


def _values_of(template: str, value: str) -> dict[str, str]:
    """The placeholder values that fill ``template`` to ``value``; empty when it does not match."""
    seen: set[str] = set()
    pattern = ""
    for index, part in enumerate(re.split(r"\{([a-z_]+)\}", template)):
        if index % 2 == 0:
            pattern += re.escape(part)
        elif part in seen:
            pattern += f"(?P={part})"
        else:
            seen.add(part)
            # Only the overlay roots value is itself a colon separated list.
            body = ".+?" if part == "overlays_root" else "[^:]+"
            pattern += f"(?P<{part}>{body})"
    matched = re.fullmatch(pattern, value)
    return matched.groupdict() if matched else {}


def _marketplace_root_from_record(home: Path, unit: Mapping[str, Any]) -> str:
    """The one registered marketplace holding every path the unit's templates require; empty otherwise."""
    required = {
        part.removeprefix("{marketplace_root}/")
        for template in (unit.get("environment") or {}).values()
        for part in str(template).split(":")
        if part.startswith("{marketplace_root}/")
    }
    if not required:
        return ""
    try:
        loaded = json.loads(
            (home / ".claude" / "plugins" / "known_marketplaces.json").read_text(
                encoding="utf-8"
            )
        )
    except (OSError, ValueError):
        return ""
    if not isinstance(loaded, dict):
        return ""
    matches: list[str] = []
    for entry in loaded.values():
        if not isinstance(entry, dict):
            continue
        location = entry.get("installLocation")
        if not isinstance(location, str) or not Path(location).is_absolute():
            continue
        root = Path(location)
        if all((root / relative).is_dir() for relative in required):
            matches.append(location)
    return matches[0] if len(matches) == 1 else ""


def with_installed_inputs(
    request: ModelRegistryUnitsRequest, unit: Mapping[str, Any]
) -> ModelRegistryUnitsRequest:
    """``request`` with each empty input it needs taken from the installed unit; a named input is kept."""
    # Agent units run on an explicitly selected remote host. Never infer
    # that destination from a service installed on the caller's machine.
    if unit.get("kind") == "agent_wake_units":
        return request
    home = Path(request.home)
    installed: dict[str, dict[str, str]] = {}
    for directory, suffix in (
        (home / ".config/systemd/user", ".service"),
        (home / "Library/LaunchAgents", ".plist"),
    ):
        for path in sorted(directory.glob(f"*{suffix}")):
            installed[path.name.removesuffix(suffix)] = unit_environment(path)
    own = installed.get(str(unit.get("label") or ""), {})
    found: dict[str, str] = {}
    for name, template in (unit.get("environment") or {}).items():
        if name in own:
            found.update(_values_of(str(template), own[name]))
    if not (request.host_name or request.ledger_host_name):
        named = {own[v] for v in _HOST_VARIABLES if own.get(v)}
        if not named:
            named = {
                env[v]
                for env in installed.values()
                for v in _HOST_VARIABLES
                if env.get(v)
            }
        if len(named) == 1:
            found["host_name"] = found["ledger_host_name"] = next(iter(named))
    if not request.watcher_serve_host and own.get("ONEX_PR_WATCHER_SERVE_HOST"):
        found["watcher_serve_host"] = own["ONEX_PR_WATCHER_SERVE_HOST"]
    if not request.marketplace_root and not found.get("marketplace_root"):
        recovered = _marketplace_root_from_record(home, unit)
        if recovered:
            found["marketplace_root"] = recovered
    update = {
        field: found[field]
        for field in (*_RECOVERED, "ledger_host_name", "watcher_serve_host")
        if found.get(field) and not getattr(request, field)
    }
    return request.model_validate({**request.model_dump(), **update})
