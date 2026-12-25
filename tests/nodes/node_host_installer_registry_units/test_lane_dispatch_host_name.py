# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane dispatch unit's ONEX_LEDGER_HOST_NAME must be the placeholder '{host_name}' so the render fills the installing host's name, not a literal baked into the contract."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)
from tests.nodes.node_host_installer_registry_units.test_overlay_root_declared_by_host_table import (
    OVERLAYS_REPO,
    handler,
    overlays_clone,
    row,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units import request

pytestmark = pytest.mark.unit

CLONE = OVERLAYS_REPO.split("/")[1]
UNIT = "lane-dispatch-systemd"
HOST_NAME = "ONEX_LEDGER_HOST_NAME"


def test_the_contract_value_of_host_name_is_the_placeholder() -> None:
    unit = load_units()[UNIT]
    assert HOST_NAME not in unit["environment"]
    assert unit["environment_inputs"][HOST_NAME] == "ledger_host_name"
    assert HOST_NAME in unit["required_environment_inputs"]


def test_the_rendered_environment_fills_the_host_name_from_the_request(
    tmp_path: Path,
) -> None:
    clone = tmp_path / "clone" / CLONE
    clone.mkdir(parents=True)
    python = tmp_path / "omni" / ".onex-dispatch-venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("#!/bin/sh\n", encoding="utf-8")
    python.chmod(0o755)
    host_handler = handler(
        (
            row(
                "host-under-test",
                **{clone.name: overlays_clone(str(tmp_path / "clone"))},
            ),
        )
    )
    env = host_handler.environment(
        request(
            tmp_path,
            unit=UNIT,
            mode="dry-run",
            host_name="host-under-test",
            ledger_host_name="host-under-test",
        ),
        load_units()[UNIT],
    )
    assert env[HOST_NAME] == "host-under-test"
