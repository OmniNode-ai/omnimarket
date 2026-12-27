# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lab host's lane cap is a declared setting: ``hosts.{name}.cap`` on the lab_hosts overlay is set through the store (OMN-24489).

The ``hosts`` list is addressed by each row's name, so the set puts the value on that host's row and on no other, and a cap the
host row refuses (below 0, or above the cores the row declares) is refused with nothing written.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import JsonValue

from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
    SettingParentMissingError,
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

OVERLAY_ID = "lab_hosts"
MODEL = "omnimarket.models.overlay_keys.model_overlay_documents:ModelLabHostsOverlay"
PATH = "hosts/[name=h201]/cap"


def hosts_document() -> dict[str, JsonValue]:
    return {
        "registry_root_candidates": ["/srv/lab/registry"],
        "hosts": [
            {"name": "h200", "target": "h200", "cap": 12, "cores": 24},
            {"name": "h201", "target": "h201", "cap": 7, "cores": 16},
            {"name": "h202", "target": "h202"},
        ],
    }


def hosts_record() -> dict[str, Any]:
    document = hosts_document()
    return ModelOverlayStoreRecord(
        overlay_id=OVERLAY_ID,
        digest=document_digest(document),
        document=document,
        source_ref=f"{OVERLAY_ID}@abc123",
        loaded_by="loader",
        loaded_at=LIVE_LOADED_AT,
    ).model_dump(mode="json")


def request(key: str, value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": key, "value": value, "actor": ACTOR}
    )


def test_the_contract_declares_the_host_cap_row() -> None:
    rows = [
        row
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID
    ]
    assert [(r["key"], r["path"], r["document_model"]) for r in rows][:1] == [
        ("hosts.{name}.cap", "hosts/[name={name}]/cap", MODEL)
    ]


async def test_a_host_cap_is_set_on_that_hosts_row_only() -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    result = await handler.handle(request("hosts.h201.cap", 4))
    assert result.setting_path == PATH
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    record = next(row for row in stored if row.get("overlay_id") == OVERLAY_ID)
    assert record["document"]["hosts"] == [
        {"name": "h200", "target": "h200", "cap": 12, "cores": 24},
        {"name": "h201", "target": "h201", "cap": 4, "cores": 16},
        {"name": "h202", "target": "h202"},
    ]
    assert record["operator_paths"] == [PATH]


async def test_a_cap_may_be_set_on_a_host_that_declares_no_cores() -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    await handler.handle(request("hosts.h202.cap", 3))
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    record = next(row for row in stored if row.get("overlay_id") == OVERLAY_ID)
    assert record["document"]["hosts"][2]["cap"] == 3


@pytest.mark.parametrize("value", [-1, 17, "4", 4.5, True, [4]])
async def test_a_cap_outside_zero_to_the_cores_is_refused_and_nothing_is_written(
    value: JsonValue,
) -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    with pytest.raises(SettingValueInvalidError, match="hosts"):
        await handler.handle(request("hosts.h201.cap", value))
    assert bus.published == []


async def test_a_cap_of_zero_and_a_cap_of_the_cores_are_taken() -> None:
    for value in (0, 16):
        handler, bus, _ = build({OVERLAY_ID: hosts_record()})
        await handler.handle(request("hosts.h201.cap", value))
        stored = [json.loads(v) for _topic, _key, v in bus.published]
        record = next(row for row in stored if row.get("overlay_id") == OVERLAY_ID)
        assert record["document"]["hosts"][1]["cap"] == value


async def test_a_host_the_table_does_not_hold_is_refused_and_not_added() -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    with pytest.raises(SettingParentMissingError):
        await handler.handle(request("hosts.h999.cap", 4))
    assert bus.published == []


@pytest.mark.parametrize(
    "key", ["hosts.host-a.target", "hosts.host-a.unit_slots", "unit_needs"]
)
async def test_another_key_of_the_host_table_is_still_refused(key: str) -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(request(key, 4))
    assert bus.published == []
