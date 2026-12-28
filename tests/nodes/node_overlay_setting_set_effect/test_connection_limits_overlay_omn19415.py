# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The database pools' connection limits are a settable setting (OMN-19415).

A pool reads ``document[service]["max_connections"]`` of the overlay
``runtime_database_connection_limits`` and refuses when none is stored, so the
settings command has to declare the overlay for a limit to be stored at all.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    OverlayNotInStoreError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, SetBus, build

pytestmark = pytest.mark.unit

OVERLAY = "runtime_database_connection_limits"
SERVICES = (
    "db_handler",
    "state_io",
    "contract_dependency",
    "baselines_compute",
    "savings_correlation",
    "dlq_plugin",
    "context_audit_consumer",
    "skill_lifecycle_consumer",
    "infra_routing_decisions_consumer",
)
DOCUMENT = {service: {"max_connections": 1} for service in SERVICES}


def _request(key: str, value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": key, "value": value, "actor": ACTOR}
    )


def _stored(bus: SetBus, topic: str) -> dict[str, Any]:
    _key, raw = bus.on(topic)[-1]
    record: dict[str, Any] = json.loads(raw)
    return record


async def test_the_first_set_creates_the_record_the_pools_read() -> None:
    handler, bus, _ = build({})
    result = await handler.handle(_request("document", DOCUMENT))
    assert _stored(bus, result.loaded_topic)["document"] == DOCUMENT


@pytest.mark.parametrize("service", SERVICES)
async def test_each_service_limit_is_set_on_its_own(service: str) -> None:
    handler, bus, _ = build({})
    await handler.handle(_request("document", DOCUMENT))
    result = await handler.handle(_request(f"{service}.max_connections", 2))
    assert result.setting_path == f"{service}/max_connections"
    assert _stored(bus, result.loaded_topic)["document"] == {
        **DOCUMENT,
        service: {"max_connections": 2},
    }


async def test_one_limit_on_an_empty_store_is_refused() -> None:
    handler, bus, _ = build({})
    with pytest.raises(OverlayNotInStoreError):
        await handler.handle(_request("db_handler.max_connections", 2))
    assert bus.published == []


@pytest.mark.parametrize(
    "value",
    [
        pytest.param({}, id="no service"),
        pytest.param({"db_handler": {}}, id="no limit"),
        pytest.param({"db_handler": {"max_connections": 0}}, id="under one"),
        pytest.param({"db_handler": {"max_connections": "5"}}, id="a string"),
        pytest.param({"db_handler": {"max_connections": True}}, id="a boolean"),
        pytest.param(
            {"db_handler": {"max_connections": 2, "min_connections": 1}},
            id="an unknown field",
        ),
        pytest.param({"DB Handler": {"max_connections": 2}}, id="not a name"),
    ],
)
async def test_a_document_the_pools_cannot_use_is_refused(value: object) -> None:
    handler, bus, _ = build({})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_request("document", value))
    assert bus.published == []
