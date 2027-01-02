# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lab host's ``min_free_disk_gb`` is a field of its row and a declared setting (OMN-28918).

The row model forbids unknown fields, so a stored value that the model does not declare refuses the whole table.
"""

from __future__ import annotations

import json

import pytest
from pydantic import JsonValue

from omnimarket.models.overlay_keys import ModelLabHostsOverlay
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

DISK_BAR_PATH = "hosts/[name=host-b]/min_free_disk_gb"


def test_a_row_with_a_disk_bar_is_read_and_the_other_rows_have_none() -> None:
    document = hosts_document()
    rows = document["hosts"]
    assert isinstance(rows, list)
    rows[1] = {**rows[1], "min_free_disk_gb": 60}
    table = ModelLabHostsOverlay.model_validate(document)
    assert [row.min_free_disk_gb for row in table.hosts] == [None, 60.0, None]


def test_the_contract_declares_the_disk_bar_row() -> None:
    rows = [
        row
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID
        and row["key"] == "hosts.{name}.min_free_disk_gb"
    ]
    assert [(r["path"], r["document_model"]) for r in rows] == [
        ("hosts/[name={name}]/min_free_disk_gb", MODEL)
    ]


async def test_the_disk_bar_is_set_on_that_hosts_row_only() -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    result = await handler.handle(request("hosts.host-b.min_free_disk_gb", 60))
    assert result.setting_path == DISK_BAR_PATH
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    record = next(row for row in stored if row.get("overlay_id") == OVERLAY_ID)
    expected = hosts_document()["hosts"]
    assert isinstance(expected, list)
    expected[1] = {**expected[1], "min_free_disk_gb": 60}
    assert record["document"]["hosts"] == expected
    assert record["operator_paths"] == [DISK_BAR_PATH]


@pytest.mark.parametrize("value", [0, -1, True, "sixty"])
async def test_a_disk_bar_that_is_not_a_positive_number_is_refused(
    value: JsonValue,
) -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    with pytest.raises(SettingValueInvalidError, match="hosts"):
        await handler.handle(request("hosts.host-b.min_free_disk_gb", value))
    assert bus.published == []
