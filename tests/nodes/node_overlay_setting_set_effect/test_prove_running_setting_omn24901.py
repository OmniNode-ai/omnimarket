# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The prove-running workflow's merge sha cache is a settable setting (OMN-24901).

Exemplar followed: tests/nodes/node_overlay_setting_set_effect/test_run_receipts_setting_omn27747.py (the contract row, then
the handler over the loopback store).
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import JsonValue

from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_prove_running_workflow.models import (
    ModelProveRunningHostsOverlay,
)
from tests.unit.nodes.node_overlay_setting_set.support import (
    ACTOR,
    LIVE_LOADED_AT,
    build,
    contract,
)

pytestmark = pytest.mark.unit

OVERLAY_ID = "node_prove_running_workflow"
MODEL = "omnimarket.nodes.node_prove_running_workflow.models.model_prove_running:ModelProveRunningHostsOverlay"


def _record() -> dict[str, Any]:
    document: dict[str, JsonValue] = {
        "hosts": ["host-a"],
        "merge_sha_cache": "/old/cache",
    }
    return ModelOverlayStoreRecord(
        overlay_id=OVERLAY_ID,
        digest=document_digest(document),
        document=document,
        source_ref=f"{OVERLAY_ID}@abc123",
        loaded_by="loader",
        loaded_at=LIVE_LOADED_AT,
    ).model_dump(mode="json")


def _request(key: str, value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": key, "value": value, "actor": ACTOR}
    )


def test_prove_running_declares_every_overlay_field_the_node_reads() -> None:
    rows = [
        row
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID
    ]
    assert sorted((r["key"], r["path"], r["document_model"]) for r in rows) == [
        ("hosts", "hosts", MODEL),
        ("merge_sha_cache", "merge_sha_cache", MODEL),
        ("prove_running", "prove_running", MODEL),
    ]
    assert set(ModelProveRunningHostsOverlay.model_fields) == {
        "hosts",
        "merge_sha_cache",
    }


async def test_prove_running_merge_sha_cache_is_set_and_loads() -> None:
    handler, bus, _ = build({OVERLAY_ID: _record()})
    result = await handler.handle(_request("merge_sha_cache", "/var/cache/sha.json"))
    assert result.setting_path == "merge_sha_cache"
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    record = next(row for row in stored if row.get("overlay_id") == OVERLAY_ID)
    loaded = ModelProveRunningHostsOverlay.model_validate(record["document"])
    assert loaded.merge_sha_cache == "/var/cache/sha.json"
    assert loaded.hosts == ("host-a",)


@pytest.mark.parametrize("value", [5, None, ["x"], True, {"a": "b"}])
async def test_prove_running_merge_sha_cache_refuses_a_non_string(
    value: JsonValue,
) -> None:
    handler, bus, _ = build({OVERLAY_ID: _record()})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_request("merge_sha_cache", value))
    assert bus.published == []


@pytest.mark.parametrize("value", [[], "host-a", 3])
async def test_prove_running_hosts_refuses_an_empty_or_non_list(
    value: JsonValue,
) -> None:
    handler, bus, _ = build({OVERLAY_ID: _record()})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_request("hosts", value))
    assert bus.published == []
