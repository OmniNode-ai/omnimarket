# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The units each host declares in a ``host_net_units.v1`` document (OMN-28167).

The restart alarm used to read one worker unit, so a model server that restarted 1,561 times alarmed nobody. Every
unit a document declares is read instead, and a unit that is added to a document is read with no further setting.
"""

from __future__ import annotations

from pathlib import PurePosixPath

import yaml

from omnimarket.models.model_net_units_overlay import ModelNetUnitsOverlay

_UNIT_DIRECTORY = PurePosixPath("/etc/systemd/system")
_UNIT_SUFFIXES = (".service", ".socket")


def declared_host_units(documents: tuple[str, ...]) -> dict[str, tuple[str, ...]]:
    """The systemd services and sockets of each host, over every document; an unreadable document raises."""
    found: dict[str, dict[str, None]] = {}
    for document in documents:
        with open(document, encoding="utf-8") as handle:
            overlay = ModelNetUnitsOverlay.model_validate(yaml.safe_load(handle))
        for unit in overlay.units.values():
            if unit.platform != "linux":
                continue
            paths = (PurePosixPath(entry.destination) for entry in unit.files)
            names = [
                unit.service,
                *unit.active_services,
                *(
                    path.name
                    for path in paths
                    if path.parent == _UNIT_DIRECTORY and path.suffix in _UNIT_SUFFIXES
                ),
            ]
            for host in unit.hosts:
                found.setdefault(host, {}).update(
                    dict.fromkeys(name for name in names if name)
                )
    return {host: tuple(names) for host, names in found.items() if names}


__all__ = ["declared_host_units"]
