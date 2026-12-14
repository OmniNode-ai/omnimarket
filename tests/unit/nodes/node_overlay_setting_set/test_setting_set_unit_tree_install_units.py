# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The unit tree install's ``units`` list is a declared setting on its effect overlay (OMN-27500).

The installer reads its units from the overlay document the settings store holds. With the key undeclared, a set was refused
(``keys declared for this overlay are []``) and the central test harness unit could not be added. A first set creates the record.
"""

from __future__ import annotations

import json

import pytest
from pydantic import JsonValue

from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import (
    ACTOR,
    LIVE_LOADED_AT,
    build,
    contract,
)

pytestmark = pytest.mark.unit

OVERLAY_ID = "node_unit_tree_install_effect"
KEY = "units"


def document() -> dict[str, JsonValue]:
    return {
        "omni_root_env": "X_ROOT",
        "units": [
            {
                "name": "example-unit",
                "host": "example-host",
                "clone_relative": "example/clone",
                "ref": "origin/dev",
                "install_relative": "example/unit",
                "record_relative": "example/unit-record.json",
                "preserve_paths": [".venv"],
                "sync_command": ["/usr/bin/env", "true"],
                "smoke_commands": [["/usr/bin/env", "true"]],
                "command_timeout_seconds": 60,
                "keep": 2,
            }
        ],
    }


def record() -> dict[str, object]:
    doc = document()
    return ModelOverlayStoreRecord(
        overlay_id=OVERLAY_ID,
        digest=document_digest(doc),
        document=doc,
        source_ref=f"{OVERLAY_ID}@abc123",
        loaded_by="loader",
        loaded_at=LIVE_LOADED_AT,
    ).model_dump(mode="json")


def req(key: str, value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": key, "value": value, "actor": ACTOR}
    )


def test_the_contract_declares_the_units_key() -> None:
    keys = [
        row["key"]
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID
    ]
    assert keys == [KEY]


async def test_the_units_list_is_set_and_reads_back() -> None:
    handler, bus, _ = build({OVERLAY_ID: record()})
    new_units = [
        {
            "name": "new-unit",
            "host": "new-host",
            "clone_relative": "new/clone",
            "ref": "origin/main",
            "install_relative": "new/unit",
            "record_relative": "new/unit-record.json",
            "preserve_paths": [".cache"],
            "sync_command": ["/bin/echo", "synced"],
            "smoke_commands": [["/bin/echo", "smoke"]],
            "command_timeout_seconds": 120,
            "keep": 5,
        }
    ]
    result = await handler.handle(req(KEY, new_units))
    assert result.setting_path == "units"
    stored = [json.loads(v) for _t, _k, v in bus.published]
    row = next(r for r in stored if r.get("overlay_id") == OVERLAY_ID)
    assert row["document"]["units"] == new_units
    assert row["document"]["omni_root_env"] == "X_ROOT"


async def test_an_empty_units_list_is_refused_and_nothing_is_published() -> None:
    handler, bus, _ = build({OVERLAY_ID: record()})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(KEY, []))
    assert bus.published == []


async def test_a_sibling_key_is_not_declared() -> None:
    handler, bus, _ = build({OVERLAY_ID: record()})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(req("omni_root_env", "Y_ROOT"))
    assert bus.published == []


async def test_the_first_set_creates_the_record_with_the_units() -> None:
    handler, bus, _ = build(live={})
    units = document()["units"]
    result = await handler.handle(req(KEY, units))
    row = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert row["document"] == {"omni_root_env": "OMNIBASE_PATH", "units": units}
