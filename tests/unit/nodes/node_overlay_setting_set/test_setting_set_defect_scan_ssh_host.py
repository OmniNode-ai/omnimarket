# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The defect scan's events source host is a declared setting: ``events_source.ssh_host`` on its effect overlay (OMN-23331).

The scan reads the dev lane host from the overlay document the settings store holds. With the key undeclared, a set was refused
(``keys declared for this overlay are []``) and the scan read UNKNOWN ssh-host-unset.
"""

from __future__ import annotations

import json

import pytest
from pydantic import JsonValue

from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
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

OVERLAY_ID = "node_delegation_events_defect_scan_effect"
KEY = "events_source.ssh_host"


def document() -> dict[str, JsonValue]:
    return {
        "events_source": {
            "ssh_host_env": "SOME_HOST_ENV",
            "compose_project": "proj",
            "service": "db",
            "database": "events",
            "db_user": "reader",
            "read_timeout_seconds": 30,
        },
        "ledger_append": {
            "command_env": "SOME_COMMAND_ENV",
            "host_env": "SOME_LEDGER_HOST_ENV",
            "timeout_seconds": 30,
        },
        "publish": {"actor": "scan-lane"},
    }


def record() -> dict[str, object]:
    doc = document()
    return ModelOverlayStoreRecord(
        overlay_id=OVERLAY_ID,
        digest=document_digest(doc),
        document=doc,
        source_ref=f"{OVERLAY_ID}@abc123",
        loaded_by="loader",
        loaded_at=LIVE_LOADED_AT,
    ).model_dump(mode="json")


def req(key: str, value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": key, "value": value, "actor": ACTOR}
    )


def test_the_contract_declares_the_scan_ssh_host() -> None:
    keys = [
        row["key"]
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID
    ]
    assert sorted(keys) == sorted(["scan", KEY, "events_source.projection_row_limit"])


async def test_the_ssh_host_is_set_and_reads_back() -> None:
    handler, bus, _ = build({OVERLAY_ID: record()})
    result = await handler.handle(req(KEY, "dev-lane-host"))
    assert result.setting_path == "events_source/ssh_host"
    stored = [json.loads(v) for _t, _k, v in bus.published]
    row = next(r for r in stored if r.get("overlay_id") == OVERLAY_ID)
    assert row["document"]["events_source"]["ssh_host"] == "dev-lane-host"
    assert row["document"]["events_source"]["service"] == "db"


async def test_an_empty_ssh_host_is_refused_and_nothing_is_written() -> None:
    handler, bus, _ = build({OVERLAY_ID: record()})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(KEY, ""))
    assert bus.published == []


async def test_a_sibling_key_is_not_declared() -> None:
    handler, bus, _ = build({OVERLAY_ID: record()})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(req("events_source.database", "other"))
    assert bus.published == []


async def test_the_whole_document_is_set_when_the_store_holds_no_record() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(req("scan", document()))
    row = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert row["document"] == document()


async def test_a_whole_document_the_overlay_model_refuses_writes_nothing() -> None:
    handler, bus, _ = build(live={})
    bad = {k: v for k, v in document().items() if k != "publish"}
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req("scan", bad))
    assert bus.published == []
