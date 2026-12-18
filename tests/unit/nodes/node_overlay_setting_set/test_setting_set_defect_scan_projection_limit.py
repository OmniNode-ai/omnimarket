# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The defect scan's projection row limit is a declared setting: ``events_source.projection_row_limit`` (OMN-23331).

The scan reads through the projection reader only when its overlay sets this key (no ssh host key). With the key
undeclared, the settings store record could not be switched off the ssh route through the declared setter, and the scan
kept reading UNKNOWN rows-read-ssh-host-key after the projection reader merged.
"""

from __future__ import annotations

import json

import pytest

from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
    SettingValueInvalidError,
)
from tests.unit.nodes.node_overlay_setting_set.support import build, contract
from tests.unit.nodes.node_overlay_setting_set.test_setting_set_defect_scan_ssh_host import (
    OVERLAY_ID,
    record,
    req,
)

pytestmark = pytest.mark.unit

KEY = "events_source.projection_row_limit"


def test_the_contract_declares_the_projection_row_limit() -> None:
    keys = [
        row["key"]
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID
    ]
    assert KEY in keys


async def test_the_projection_row_limit_is_set_and_reads_back() -> None:
    handler, bus, _ = build({OVERLAY_ID: record()})
    result = await handler.handle(req(KEY, 5000))
    assert result.setting_path == "events_source/projection_row_limit"
    stored = [json.loads(v) for _t, _k, v in bus.published]
    row = next(r for r in stored if r.get("overlay_id") == OVERLAY_ID)
    assert row["document"]["events_source"]["projection_row_limit"] == 5000
    assert row["document"]["events_source"]["service"] == "db"


async def test_a_zero_projection_row_limit_is_refused_and_nothing_is_written() -> None:
    handler, bus, _ = build({OVERLAY_ID: record()})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(KEY, 0))
    assert bus.published == []


async def test_an_undeclared_sibling_is_still_refused() -> None:
    handler, bus, _ = build({OVERLAY_ID: record()})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(req("events_source.read_timeout_seconds", 5))
    assert bus.published == []
