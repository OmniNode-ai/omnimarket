# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``delegation_eval_sources.read_dsn_env`` is a declared setting: the defect scan's projection read names its DSN variable (OMN-23331).

Exemplar followed: test_setting_set_defect_scan_projection_limit.py. Without the declaration the one key the scan's typed
refusal names could not be set through the declared setter.
"""

from __future__ import annotations

import json

import pytest

from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import build, contract
from tests.unit.nodes.node_overlay_setting_set.test_setting_set_defect_scan_ssh_host import (
    ACTOR,
)

pytestmark = pytest.mark.unit

OVERLAY_ID = "delegation_eval_sources"
KEY = "read_dsn_env"


def _req(key: str, value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": key, "value": value, "actor": ACTOR}
    )


def test_the_contract_declares_the_read_dsn_env() -> None:
    keys = [
        row["key"]
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID
    ]
    assert keys == [KEY]


async def test_the_read_dsn_env_is_set_and_reads_back() -> None:
    handler, bus, _ = build({})
    result = await handler.handle(_req(KEY, "DELEGATION_READ_DSN"))
    assert result.setting_path == KEY
    row = next(
        r
        for r in (json.loads(v) for _t, _k, v in bus.published)
        if r["overlay_id"] == OVERLAY_ID
    )
    assert row["document"] == {"read_dsn_env": "DELEGATION_READ_DSN"}


async def test_an_undeclared_sibling_is_refused() -> None:
    handler, bus, _ = build({})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(_req("dsn", "x"))
    assert bus.published == []
