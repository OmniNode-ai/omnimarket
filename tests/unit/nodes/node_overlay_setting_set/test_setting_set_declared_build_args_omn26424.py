# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The declared settings register's build-argument list is set through the store (OMN-26424).

A new build-argument declaration goes into the store's ``declared_settings`` record, and the set marks the list
operator-set so the hourly loader keeps it. The undeclared-read check then counts the new name declared. A line the
check cannot read as a declaration is refused: stored, it would look like a good set and declare nothing.
"""

from __future__ import annotations

import json

import pytest
from pydantic import JsonValue

from omnimarket.handlers.overlay_store.setting_paths import refresh_document
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_undeclared_read_check_compute.handlers.handler_undeclared_read_check import (
    declared_names,
)
from tests.unit.nodes.node_overlay_setting_set.support import (
    ACTOR,
    LIVE_LOADED_AT,
    build,
)

pytestmark = pytest.mark.unit

OVERLAY = "declared_settings"
KEY = "declared_build_args"
HELD = (
    "OmniNode-ai/omnibase_infra:docker/Dockerfile.runtime "
    "PREBUILT_ACTIVE_RUNTIME_PACKAGES=omnibase_infra,omnimarket"
)
ADDED = "OmniNode-ai/omnimarket:Dockerfile.runtime EXAMPLE_BUILD_ARG=build-argument"
DOCUMENT: dict[str, JsonValue] = {
    "schema_version": 1,
    "declared_at": "2026-12-05",
    "declared_repo_variables": ["OmniNode-ai/omnimarket ENABLE_SMART_TESTS=true"],
    KEY: [HELD],
}


def live() -> dict[str, dict[str, JsonValue]]:
    record = ModelOverlayStoreRecord(
        overlay_id=OVERLAY,
        digest=document_digest(DOCUMENT),
        document=DOCUMENT,
        source_ref="declared_settings@abc123",
        loaded_by="loader",
        loaded_at=LIVE_LOADED_AT,
    ).model_dump(mode="json")
    return {OVERLAY: record}


def req(value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": KEY, "value": value, "actor": ACTOR}
    )


async def test_a_set_adding_one_line_is_kept_and_the_check_counts_the_name_declared() -> (
    None
):
    assert "EXAMPLE_BUILD_ARG" not in declared_names({OVERLAY: DOCUMENT})[0]
    handler, bus, _ = build(live=live())
    result = await handler.handle(req([HELD, ADDED]))
    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert record["document"][KEY] == [HELD, ADDED]
    assert (
        record["document"]["declared_repo_variables"]
        == DOCUMENT["declared_repo_variables"]
    )
    assert KEY in record["operator_paths"]
    names, _ = declared_names({OVERLAY: record["document"]})
    assert {"EXAMPLE_BUILD_ARG", "PREBUILT_ACTIVE_RUNTIME_PACKAGES"} <= names
    # The hourly loader refreshes from the repository's document and keeps the operator-set list.
    refreshed = refresh_document(DOCUMENT, record["document"], record["operator_paths"])
    assert refreshed.document[KEY] == [HELD, ADDED]


@pytest.mark.parametrize("value", [ADDED, [HELD, 7]])
async def test_a_value_that_is_not_a_list_of_strings_publishes_nothing(
    value: JsonValue,
) -> None:
    handler, bus, _ = build(live=live())
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(value))
    assert bus.published == []


@pytest.mark.parametrize(
    "line",
    [
        "OmniNode-ai/omnimarket EXAMPLE_BUILD_ARG",
        "EXAMPLE_BUILD_ARG=build-argument",
        "OmniNode-ai/omnimarket  EXAMPLE_BUILD_ARG=build-argument",
    ],
    ids=["no-equals-sign", "no-scope", "two-spaces"],
)
async def test_a_line_the_check_cannot_read_is_refused_and_publishes_nothing(
    line: str,
) -> None:
    names, _ = declared_names({OVERLAY: {**DOCUMENT, KEY: [HELD, line]}})
    assert "EXAMPLE_BUILD_ARG" not in names, "the check would count this line"
    handler, bus, _ = build(live=live())
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req([HELD, line]))
    assert bus.published == []
