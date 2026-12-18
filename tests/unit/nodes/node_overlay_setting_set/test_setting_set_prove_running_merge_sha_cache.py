# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The prove-running workflow overlay's merge_sha_cache key is declared settable: a set against a live record or an empty store is admitted and the stored document validates with the model."""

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
from omnimarket.nodes.node_prove_running_workflow.models.model_prove_running import (
    ModelProveRunningHostsOverlay,
)
from tests.unit.nodes.node_overlay_setting_set.support import (
    ACTOR,
    LIVE_LOADED_AT,
    NOW,
    build,
    contract,
)

pytestmark = pytest.mark.unit

OVERLAY_ID = "node_prove_running_workflow"
KEY = "merge_sha_cache"
DOC_MODEL = (
    "omnimarket.nodes.node_prove_running_workflow.models."
    "model_prove_running:ModelProveRunningHostsOverlay"
)
CACHE_PATH = "/var/tmp/merge_sha_cache.json"


def hosts_document() -> dict[str, JsonValue]:
    return {"hosts": ["host-a"]}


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


def req(key: str, value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": key, "value": value, "actor": ACTOR}
    )


def test_contract_declares_the_merge_sha_cache_row() -> None:
    """The overlay contract declares the merge_sha_cache key with the correct path and document model."""
    rows = [
        (row["key"], row["path"], row["document_model"])
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID
    ]
    assert rows == [(KEY, KEY, DOC_MODEL)]


async def test_set_on_live_record_is_admitted_and_stored() -> None:
    """A set against a live record whose document is {hosts: ["host-a"]} is admitted and the stored document has hosts and merge_sha_cache and validates with the model."""
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    result = await handler.handle(req(KEY, CACHE_PATH))
    assert result.previous_present is False
    assert result.set_at == NOW
    ((_, record_raw),) = bus.on(result.loaded_topic)
    record = json.loads(record_raw)
    document = record["document"]
    assert document["hosts"] == ["host-a"]
    assert document["merge_sha_cache"] == CACHE_PATH
    validated = ModelProveRunningHostsOverlay.model_validate(document)
    assert validated.hosts == ("host-a",)
    assert validated.merge_sha_cache == CACHE_PATH
    assert record["loaded_by"] == ACTOR
    assert record["operator_paths"] == [KEY]
    assert len(bus.on(result.audit_topic)) == 1


@pytest.mark.parametrize("bad_value", [42, None, ["a"]])
async def test_a_value_that_is_not_a_string_is_refused_and_nothing_is_published(
    bad_value: object,
) -> None:
    """The document model types merge_sha_cache as a string, so another value is refused."""
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(KEY, bad_value))
    assert bus.published == []
