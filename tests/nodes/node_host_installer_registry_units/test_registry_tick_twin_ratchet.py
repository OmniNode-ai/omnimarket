# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: every macOS registry_module_tick unit has a systemd twin or is bound (OMN-27511).

A launchd tick declared with no Linux form is a hand-written port the day it moves off the Mac. A unit has a twin when
another systemd registry_module_tick unit runs the same module, or the unit carries a ``systemd`` block or ``twin: systemd``
(rendered from the unit's own fields). A unit that cannot run on a Linux host says why in ``bound_to``: a seat login, the
Keychain or a macOS-only dependency.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)

pytestmark = pytest.mark.unit

Units = dict[str, dict[str, Any]]


def unbound_without_twin(units: Units) -> list[str]:
    """The macOS registry_module_tick units with neither a systemd twin nor a ``bound_to`` reason, sorted."""
    ticks = {
        name: unit
        for name, unit in units.items()
        if unit.get("kind") == "registry_module_tick"
    }
    systemd_modules = {
        unit.get("module")
        for unit in ticks.values()
        if unit.get("platform") == "systemd"
    }
    offending = []
    for name, unit in ticks.items():
        if unit.get("platform") != "launchd":
            continue
        has_twin = (
            unit.get("module") in systemd_modules
            or isinstance(unit.get("systemd"), dict)
            or unit.get("twin") == "systemd"
        )
        if not has_twin and not unit.get("bound_to"):
            offending.append(name)
    return sorted(offending)


def test_every_macos_tick_has_a_systemd_twin_or_is_bound() -> None:
    offending = unbound_without_twin(load_units())
    assert offending == [], (
        f"{len(offending)} launchd registry_module_tick units have no systemd twin and no bound_to: {offending}"
    )


def test_bound_to_is_a_reason_not_a_flag() -> None:
    bad = sorted(
        name
        for name, unit in load_units().items()
        if "bound_to" in unit
        and not (isinstance(unit["bound_to"], str) and unit["bound_to"].strip())
    )
    assert bad == []


def test_the_ratchet_reports_a_unit_with_no_twin_and_clears_the_other_forms() -> None:
    base: dict[str, Any] = {
        "kind": "registry_module_tick",
        "platform": "launchd",
        "module": "m.a",
    }
    assert unbound_without_twin({"a": dict(base)}) == ["a"]
    assert unbound_without_twin({"a": {**base, "twin": "systemd"}}) == []
    assert unbound_without_twin({"a": {**base, "bound_to": "seat login"}}) == []
    assert unbound_without_twin({"a": {**base, "systemd": {"label": "x"}}}) == []
    sibling = {"kind": "registry_module_tick", "platform": "systemd", "module": "m.a"}
    assert unbound_without_twin({"a": dict(base), "a-systemd": sibling}) == []
