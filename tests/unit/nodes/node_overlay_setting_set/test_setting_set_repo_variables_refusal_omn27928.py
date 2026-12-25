# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settable path of repo_variables refuses a marked name and a marked inline value (OMN-27928).

The set publishes the whole record and an audit row holding the new value, so an entry that carries a refuse marker has
to be refused before anything is published, not only later by the write node.
"""

from __future__ import annotations

import copy
import json

import pytest
from pydantic import JsonValue

from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import (
    ACTOR,
    LIVE_LOADED_AT,
    build,
)

pytestmark = pytest.mark.unit

OVERLAY = "node_github_repo_write_effect"
KEY = "repo_variables"
NAME_MARKER = "SECRET"
VALUE_MARKER = "BEGIN PRIVATE KEY"
HELD_ENTRY: dict[str, JsonValue] = {
    "repository": "example/repo",
    "name": "HELD_VARIABLE",
    "value": "held",
}
DOCUMENT: dict[str, JsonValue] = {
    "pr_label": {"allowed_labels": ["example"]},
    KEY: {
        "entries": [HELD_ENTRY],
        "refuse_name_markers": [NAME_MARKER],
        "refuse_value_markers": [VALUE_MARKER],
    },
}


def live() -> dict[str, dict[str, JsonValue]]:
    record = ModelOverlayStoreRecord(
        overlay_id=OVERLAY,
        digest=document_digest(DOCUMENT),
        document=DOCUMENT,
        source_ref=f"{OVERLAY}@abc123",
        loaded_by="loader",
        loaded_at=LIVE_LOADED_AT,
    ).model_dump(mode="json")
    return {OVERLAY: record}


def req(entry: dict[str, JsonValue]) -> ModelOverlaySettingSetRequest:
    block = copy.deepcopy(DOCUMENT[KEY])
    assert isinstance(block, dict)
    block["entries"] = [HELD_ENTRY, entry]
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": KEY, "value": block, "actor": ACTOR}
    )


def entry(name: str, value: JsonValue, fmt: str = "text") -> dict[str, JsonValue]:
    return {"repository": "example/repo", "name": name, "value": value, "format": fmt}


async def test_a_new_unmarked_entry_is_accepted() -> None:
    handler, bus, _ = build(live=live())
    result = await handler.handle(req(entry("NEW_VARIABLE", "plain")))
    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    names = [e["name"] for e in record["document"][KEY]["entries"]]
    assert names == ["HELD_VARIABLE", "NEW_VARIABLE"]


@pytest.mark.parametrize("name", ["MY_SECRET_VARIABLE", "my_secret_variable"])
async def test_a_name_carrying_a_refuse_name_marker_publishes_nothing(
    name: str,
) -> None:
    handler, bus, _ = build(live=live())
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(entry(name, "plain")))
    assert bus.published == []


@pytest.mark.parametrize(
    ("value", "fmt"),
    [
        (f"-----{VALUE_MARKER}-----", "text"),
        (f"-----{VALUE_MARKER.lower()}-----", "text"),
        ({"nested": [f"-----{VALUE_MARKER}-----"]}, "json_compact"),
    ],
)
async def test_an_inline_value_carrying_a_refuse_value_marker_publishes_nothing(
    value: JsonValue, fmt: str
) -> None:
    handler, bus, _ = build(live=live())
    with pytest.raises(SettingValueInvalidError) as refused:
        await handler.handle(req(entry("NEW_VARIABLE", value, fmt)))
    assert VALUE_MARKER.lower() not in str(refused.value).lower()
    assert bus.published == []
