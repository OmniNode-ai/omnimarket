# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lab host's ``unit_slots`` and ``codex`` cells are declared settings on the lab_hosts overlay (OMN-28167).

The number of lab units one serve of a host runs at once is raised one step at a time and taken back the same way, so it
is set through the store, which keeps the previous value in its audit row, and lands on that host's row only.
"""

from __future__ import annotations

import json

import pytest
from pydantic import JsonValue

from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from tests.unit.nodes.node_overlay_setting_set.support import build, contract
from tests.unit.nodes.node_overlay_setting_set.test_setting_set_lab_hosts_tmp_cache_roots import (
    MODEL,
    OVERLAY_ID,
    hosts_document,
    hosts_record,
    request,
)

pytestmark = pytest.mark.unit

UNIT_SLOTS_PATH = "hosts/[name=host-b]/unit_slots"


def test_the_contract_declares_the_unit_slots_row() -> None:
    rows = [
        row
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID and row["key"] == "hosts.{name}.unit_slots"
    ]
    assert [(r["path"], r["document_model"]) for r in rows] == [
        ("hosts/[name={name}]/unit_slots", MODEL)
    ]


async def test_unit_slots_is_set_on_that_hosts_row_only() -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    result = await handler.handle(request("hosts.host-b.unit_slots", 4))
    assert result.setting_path == UNIT_SLOTS_PATH
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    record = next(row for row in stored if row.get("overlay_id") == OVERLAY_ID)
    expected = hosts_document()["hosts"]
    assert isinstance(expected, list)
    expected[1] = {**expected[1], "unit_slots": 4}
    assert record["document"]["hosts"] == expected
    assert record["operator_paths"] == [UNIT_SLOTS_PATH]


@pytest.mark.parametrize("value", [0, -1, 65, True, "many", 2.5])
async def test_unit_slots_outside_the_row_model_is_refused_and_nothing_is_written(
    value: JsonValue,
) -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    with pytest.raises(SettingValueInvalidError, match="hosts"):
        await handler.handle(request("hosts.host-b.unit_slots", value))
    assert bus.published == []


async def test_codex_is_set_on_that_hosts_row_only() -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    result = await handler.handle(request("hosts.host-b.codex", True))
    assert result.setting_path == "hosts/[name=host-b]/codex"
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    record = next(row for row in stored if row.get("overlay_id") == OVERLAY_ID)
    expected = hosts_document()["hosts"]
    assert isinstance(expected, list)
    expected[1] = {**expected[1], "codex": True}
    assert record["document"]["hosts"] == expected


@pytest.mark.parametrize("value", [1, 0, "true", "yes", []])
async def test_a_codex_value_that_is_not_true_or_false_is_refused(
    value: JsonValue,
) -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    with pytest.raises(SettingValueInvalidError, match="hosts"):
        await handler.handle(request("hosts.host-b.codex", value))
    assert bus.published == []
