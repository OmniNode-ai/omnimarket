# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The gateway workflow terminal writer's whole document is a declared setting (OMN-27508).

The writer reads its overlay from the settings store only (OMN-27465) and has no contract default, so a store with no record of
it refuses every delegation terminal and the gateway workflow row never leaves ``published``.
"""

from __future__ import annotations

import json

import pytest

from omnimarket.nodes.node_gateway_workflow_terminal_effect.models.model_gateway_terminal_overlay import (
    ModelGatewayTerminalOverlay,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, contract

pytestmark = pytest.mark.unit

OVERLAY = "node_gateway_workflow_terminal_effect"
DOCUMENT = {
    "database": {
        "secret_resolver_config_path": "/app/data/delegation/secret_resolver.yaml",
        "dsn_logical_name": "gateway.database.dsn",
        "pool_max_size": 2,
        "query_timeout_seconds": 10,
    },
    "broker_bootstrap_servers_env": "KAFKA_BOOTSTRAP_SERVERS",
    "publish_timeout_seconds": 10,
}


def req(key: str, value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": key, "value": value, "actor": ACTOR}
    )


def test_the_contract_declares_the_terminal_document() -> None:
    rows = {(r["overlay_id"], r["key"]) for r in contract()["settable_settings"]}
    assert (OVERLAY, "terminal") in rows


async def test_the_first_set_creates_the_record_the_writer_reads() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(req("terminal", DOCUMENT))
    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert record["document"] == DOCUMENT
    loaded = ModelGatewayTerminalOverlay.model_validate(record["document"])
    assert loaded.database.dsn_logical_name == "gateway.database.dsn"


async def test_a_document_without_the_database_writes_nothing() -> None:
    handler, bus, _ = build(live={})
    bad = {k: v for k, v in DOCUMENT.items() if k != "database"}
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req("terminal", bad))
    assert bus.published == []


async def test_a_key_inside_the_document_is_not_declared() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(req("database.dsn_logical_name", "gateway.database.dsn"))
    assert bus.published == []
