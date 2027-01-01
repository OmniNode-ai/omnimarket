# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A default removed from a served workflow's contract is compared with the units that lean on it.

A workflow refuses to work while a setting is blank unless its contract says ``runs_while_blank``. Each such setting with
no default must be declared by every unit that serves the workflow.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)

pytestmark = pytest.mark.unit

UNIT = "temporal-worker-systemd"
CLOSER = "node_sprint_closer_effect"
LANE = "ONEX_SPRINT_CLOSER_BUS_LANE"
PLUGIN_RECORD = "ONEX_SPRINT_CLOSER_PLUGIN_RECORD"


node_contract = HandlerRegistryUnits.node_contract


def undeclared_blank_settings(
    units: dict[str, dict[str, Any]], read: Any = None
) -> list[tuple[str, str, str]]:
    return HandlerRegistryUnits(units=units).undeclared_blank_settings(read)


def _with_default_removed(variable: str) -> Any:
    def read(node: str) -> dict[str, Any]:
        contract = copy.deepcopy(dict(node_contract(node)))
        if node == CLOSER:
            contract["env_dependencies"][variable]["default"] = ""
        return contract

    return read


def test_every_declared_unit_holds_what_its_served_workflows_need() -> None:
    assert undeclared_blank_settings(load_units()) == []


def test_a_removed_default_is_missing_in_the_unit() -> None:
    found = undeclared_blank_settings(
        load_units(), _with_default_removed(PLUGIN_RECORD)
    )
    assert found == [(PLUGIN_RECORD, "sprint-closer", UNIT)]


def test_a_removed_default_is_missing_in_the_unit_that_lost_the_lane() -> None:
    units = copy.deepcopy(load_units())
    read = _with_default_removed(LANE)
    assert undeclared_blank_settings(units, read) == []
    del units[UNIT]["environment"][LANE]
    assert undeclared_blank_settings(units, read) == [(LANE, "sprint-closer", UNIT)]


def test_a_removed_default_is_missing_in_the_unit_even_with_no_default_key() -> None:
    def read(node: str) -> dict[str, Any]:
        contract = copy.deepcopy(dict(node_contract(node)))
        if node == CLOSER:
            del contract["env_dependencies"][PLUGIN_RECORD]["default"]
        return contract

    assert undeclared_blank_settings(load_units(), read) == [
        (PLUGIN_RECORD, "sprint-closer", UNIT)
    ]


def test_an_optional_host_input_does_not_count_as_declared() -> None:
    units = copy.deepcopy(load_units())
    units[UNIT]["environment_inputs"][PLUGIN_RECORD] = "appender_root"
    found = undeclared_blank_settings(units, _with_default_removed(PLUGIN_RECORD))
    assert found == [(PLUGIN_RECORD, "sprint-closer", UNIT)]


def test_a_host_file_input_counts_only_on_a_unit_with_an_environment_file() -> None:
    units = copy.deepcopy(load_units())
    units[UNIT]["host_file_inputs"] = [PLUGIN_RECORD]
    read = _with_default_removed(PLUGIN_RECORD)
    assert undeclared_blank_settings(units, read) == []
    del units[UNIT]["environment_file"]
    assert undeclared_blank_settings(units, read) == [
        (PLUGIN_RECORD, "sprint-closer", UNIT)
    ]
