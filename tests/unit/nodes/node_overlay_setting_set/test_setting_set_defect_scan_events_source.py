# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation events defect scan's events source host is a settable store setting (OMN-23331).

The scan reads delegation_events over ssh and takes the host from ``events_source.ssh_host`` of its overlay in the settings store.
With the key undeclared a store write was refused, so the host could not be set and every scan read UNKNOWN ``ssh-host-unset``.
"""

from __future__ import annotations

import json

import pytest

from omnimarket.nodes.node_delegation_events_defect_scan_effect.overlay import (
    NODE_NAME,
    ModelDefectScanEffectOverlay,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    OverlayNotInStoreError,
    SettingNotDeclaredError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

DOCUMENT = {
    "events_source": {
        "ssh_host_env": "EXAMPLE_RUNTIME_SSH_HOST",
        "compose_project": "example-project",
        "service": "postgres",
        "database": "example_db",
        "db_user": "example_user",
        "read_timeout_seconds": 60,
    },
    "ledger_append": {
        "command_env": "EXAMPLE_LEDGER_APPEND_COMMAND",
        "host_env": "EXAMPLE_LEDGER_HOST_NAME",
        "timeout_seconds": 60,
    },
    "publish": {"actor": f"node:{NODE_NAME}"},
}
HOST = "scan-host.example.invalid"


def req(key: str, value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": NODE_NAME, "key": key, "value": value, "actor": ACTOR}
    )


async def test_the_ssh_host_is_set_in_the_store_and_the_overlay_loads_it() -> None:
    handler, bus, _ = build(live={})
    await handler.handle(req("scan", DOCUMENT))
    result = await handler.handle(req("events_source.ssh_host", HOST))
    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert record["document"]["events_source"]["ssh_host"] == HOST
    loaded = ModelDefectScanEffectOverlay.model_validate(record["document"])
    assert loaded.events_source.ssh_host == HOST


async def test_the_whole_document_is_declared_so_the_first_record_can_be_set() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(req("scan", DOCUMENT))
    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert record["document"] == DOCUMENT


async def test_the_ssh_host_on_an_empty_store_is_refused_until_the_document_is_set() -> (
    None
):
    handler, bus, _ = build(live={})
    with pytest.raises(OverlayNotInStoreError):
        await handler.handle(req("events_source.ssh_host", HOST))
    assert bus.published == []


async def test_an_empty_ssh_host_writes_nothing() -> None:
    handler, bus, _ = build(live={})
    await handler.handle(req("scan", DOCUMENT))
    before = len(bus.published)
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req("events_source.ssh_host", ""))
    assert len(bus.published) == before


async def test_a_sibling_key_is_not_declared() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(req("events_source.service", "other"))
    assert bus.published == []
