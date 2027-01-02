# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lab host's adopt-merged minute is a declared setting: ``hosts.{name}.adopt_merged_minute`` (OMN-25621).

The set puts the minute on the named host's row only. A value that is not a whole number from 0 to 59 is refused with
nothing written, and a table file that carries the key still loads.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import JsonValue

from omnimarket.handlers.overlay_keys import (
    LAB_HOSTS_FILE_ENV,
    resolve_lab_hosts_table,
)
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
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
KEY = "hosts.{name}.adopt_merged_minute"
MODEL = "omnimarket.models.overlay_keys.model_overlay_documents:ModelLabHostsOverlay"


def hosts_record() -> dict[str, Any]:
    document: dict[str, JsonValue] = {
        "registry_root_candidates": ["/srv/lab/registry"],
        "hosts": [
            {"name": "host-a", "target": "host-a"},
            {"name": "host-b", "target": "host-b"},
        ],
    }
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


def test_the_contract_declares_the_adopt_merged_minute_row() -> None:
    rows = [
        row
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID and row["key"] == KEY
    ]
    assert [(r["path"], r["document_model"]) for r in rows] == [
        ("hosts/[name={name}]/adopt_merged_minute", MODEL)
    ]


@pytest.mark.parametrize("minute", [0, 35, 59])
async def test_the_minute_is_set_on_that_hosts_row_only(minute: int) -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    result = await handler.handle(request("hosts.host-b.adopt_merged_minute", minute))
    path = "hosts/[name=host-b]/adopt_merged_minute"
    assert result.setting_path == path
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    record = next(row for row in stored if row.get("overlay_id") == OVERLAY_ID)
    assert record["document"]["hosts"] == [
        {"name": "host-a", "target": "host-a"},
        {"name": "host-b", "target": "host-b", "adopt_merged_minute": minute},
    ]
    assert record["operator_paths"] == [path]


@pytest.mark.parametrize("value", [-1, 60, "5", 5.0, 5.5, True, [5]])
async def test_a_value_that_is_not_a_minute_is_refused_and_nothing_is_written(
    value: JsonValue,
) -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    with pytest.raises(SettingValueInvalidError, match="hosts"):
        await handler.handle(request("hosts.host-b.adopt_merged_minute", value))
    assert bus.published == []


async def test_a_host_the_table_does_not_hold_is_refused_and_not_added() -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    with pytest.raises(SettingParentMissingError):
        await handler.handle(request("hosts.host-z.adopt_merged_minute", 5))
    assert bus.published == []


def test_a_table_file_with_the_key_loads_and_an_omitted_key_reads_none(
    tmp_path: Path,
) -> None:
    table = tmp_path / "lab_hosts.json"
    table.write_text(
        json.dumps(
            {
                "hosts": [
                    {"name": "host-a", "target": "host-a", "adopt_merged_minute": 20},
                    {"name": "host-b", "target": "host-b"},
                ]
            }
        ),
        encoding="utf-8",
    )
    loaded = resolve_lab_hosts_table({LAB_HOSTS_FILE_ENV: str(table)})
    assert [host.adopt_merged_minute for host in loaded.hosts] == [20, None]
