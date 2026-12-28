# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The prove-running overlay's first record is writable through the setting setter (OMN-24901).

Exemplar followed: test_setting_set_write_guard_allowed_roots_omn27798.py (the whole-document row, then the handler over the
loopback store). The hosts value here is a synthetic host name, never a real one.
"""

from __future__ import annotations

import json

import pytest

from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    OverlayNotInStoreError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_prove_running_workflow.models.model_prove_running import (
    ModelProveRunningHostsOverlay,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, contract

pytestmark = pytest.mark.unit

OVERLAY = "node_prove_running_workflow"
DOCUMENT = {"hosts": ["synthetic-host-a"], "merge_sha_cache": "cache/merge_sha.json"}


def req(key: str, value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": key, "value": value, "actor": ACTOR}
    )


def test_prove_running_declares_one_whole_document_row_beside_the_key_rows() -> None:
    rows = [r for r in contract()["settable_settings"] if r["overlay_id"] == OVERLAY]
    whole = [r for r in rows if r.get("whole_document")]
    assert [(r["key"], r.get("first_document")) for r in whole] == [
        ("prove_running", {})
    ]
    assert {r["key"] for r in rows} >= {"hosts", "merge_sha_cache"}


async def test_first_set_against_an_empty_store_writes_the_whole_document() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(req("prove_running", DOCUMENT))
    assert result.previous_present is False
    ((_, raw),) = bus.on(result.loaded_topic)
    stored = json.loads(raw)["document"]
    assert stored == DOCUMENT
    assert ModelProveRunningHostsOverlay.model_validate(stored).hosts == (
        "synthetic-host-a",
    )


async def test_key_rows_still_set_against_a_live_record() -> None:
    handler, bus, _ = build(live={})
    await handler.handle(req("prove_running", DOCUMENT))
    result = await handler.handle(req("merge_sha_cache", "other/cache.json"))
    assert result.previous_value == "cache/merge_sha.json"
    ((_, raw),) = bus.on(result.loaded_topic)[-1:]
    assert json.loads(raw)["document"]["merge_sha_cache"] == "other/cache.json"


async def test_key_row_on_an_empty_store_is_still_refused_with_nothing_written() -> (
    None
):
    handler, bus, _ = build(live={})
    with pytest.raises(OverlayNotInStoreError):
        await handler.handle(req("merge_sha_cache", "cache/merge_sha.json"))
    assert bus.published == []


async def test_first_document_without_hosts_is_refused_with_nothing_written() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req("prove_running", {"merge_sha_cache": "x"}))
    assert bus.published == []
