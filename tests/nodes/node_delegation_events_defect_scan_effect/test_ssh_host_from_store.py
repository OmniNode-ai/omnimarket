# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The defect scan reads the dev lane host the settings store declares, or refuses naming the setting it lacks (OMN-27072)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_delegation_events_defect_scan_effect.adapters.events_source import (
    SshPostgresDefectEventSource,
)
from omnimarket.nodes.node_delegation_events_defect_scan_effect.overlay import (
    NODE_NAME,
    load_overlay,
)
from tests.nodes.node_delegation_events_defect_scan_effect.defect_scan_run_support import (
    OVERLAY_FILE,
    FakeRunner,
    answer,
    db_row,
)

pytestmark = pytest.mark.unit

STORED_HOST = "ops@dev-lane.example"


def _document(**events_source: Any) -> dict[str, Any]:
    document: dict[str, Any] = yaml.safe_load(OVERLAY_FILE.read_text(encoding="utf-8"))
    document["events_source"].update(events_source)
    return document


class _Store:
    """A settings store holding one record of the scan's overlay."""

    def __init__(self, document: dict[str, Any]) -> None:
        self._document = document

    async def write_version(self, record: Mapping[str, Any]) -> bool:
        return False

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        assert overlay_id == NODE_NAME
        return {"document": self._document}


def test_defect_scan_ssh_host_the_store_declares_the_dev_lane_host() -> None:
    overlay = load_overlay({}, store=_Store(_document(ssh_host=STORED_HOST)))
    runner = FakeRunner(answer([db_row()]))
    read = SshPostgresDefectEventSource(overlay.events_source, {}, runner).read(86400)
    assert read.error is None
    ((argv, _script, _timeout),) = runner.calls
    assert argv[-2:] == [STORED_HOST, "bash -s"]


def test_defect_scan_ssh_host_without_the_setting_refuses_naming_it() -> None:
    overlay = load_overlay({}, store=_Store(_document()))
    runner = FakeRunner(answer([]))
    read = SshPostgresDefectEventSource(overlay.events_source, {}, runner).read(86400)
    assert read.error is not None
    assert "events_source.ssh_host" in read.error
    assert NODE_NAME in read.error
    assert "TEST_RUNTIME_SSH_HOST" in read.error
    assert runner.calls == []


def test_defect_scan_ssh_host_variable_still_serves_a_bootstrap_host() -> None:
    overlay = load_overlay({}, store=_Store(_document()))
    runner = FakeRunner(answer([db_row()]))
    environ = {"TEST_RUNTIME_SSH_HOST": "boot@host.example"}
    read = SshPostgresDefectEventSource(overlay.events_source, environ, runner).read(
        86400
    )
    assert read.error is None
    assert runner.calls[0][0][-2] == "boot@host.example"
