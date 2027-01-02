# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The collaborator logins of the hygiene collaborator roster are a declared setting of the settings store (OMN-27211)."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from omnimarket.models.overlay_documents.model_registry_documents import (
    ModelVocabularyOverlay,
)
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

OVERLAY_ID = "hygiene_collaborator_roster"


def _request(value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {
            "overlay_id": OVERLAY_ID,
            "key": "collaborator_logins",
            "value": value,
            "actor": ACTOR,
        }
    )


async def test_collaborator_logins_is_set_on_a_store_with_no_record() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(_request(["account-one"]))
    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert record["overlay_id"] == OVERLAY_ID
    assert record["document"] == {
        "schema_version": 1,
        "collaborator_logins": ["account-one"],
    }
    ModelVocabularyOverlay.model_validate(record["document"])


async def test_an_old_record_keeps_its_other_keys_when_collaborator_logins_is_set() -> (
    None
):
    """Only a set writes this record, so the age bound of a loader-asserted record does not apply to it."""
    document = {
        "schema_version": 1,
        "collaborator_logins": ["account-one"],
        "collaborator_logins_resolved_at": "2026-01-01T00:00:00Z",
    }
    old = ModelOverlayStoreRecord(
        overlay_id=OVERLAY_ID,
        digest=document_digest(document),
        document=document,
        source_ref=f"{OVERLAY_ID}@abc123",
        loaded_by="loader",
        loaded_at=datetime(2026, 1, 1, tzinfo=UTC),
    ).model_dump(mode="json")
    handler, bus, _ = build(live={OVERLAY_ID: old})
    result = await handler.handle(_request(["account-two"]))
    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert record["document"] == {
        "schema_version": 1,
        "collaborator_logins": ["account-two"],
        "collaborator_logins_resolved_at": "2026-01-01T00:00:00Z",
    }


@pytest.mark.parametrize("value", ["account-one", [1], {"a": "b"}, None])
async def test_a_value_that_is_not_a_list_of_logins_is_refused(value: object) -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_request(value))
    assert bus.published == []
