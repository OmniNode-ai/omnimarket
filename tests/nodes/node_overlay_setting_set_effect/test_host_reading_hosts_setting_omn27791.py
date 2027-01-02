# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host reading's host list is a settable setting (OMN-27791).

Exemplar followed: test_run_receipts_setting_omn27747.py (the contract row, then the handler over the loopback store).
The host name below is synthetic.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import JsonValue

from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_host_reading_effect.overlay import (
    NODE_NAME,
    ModelHostReadingOverlay,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.nodes.node_host_reading_effect.host_reading_support import overlay
from tests.unit.nodes.node_overlay_setting_set.support import (
    ACTOR,
    LIVE_LOADED_AT,
    build,
    contract,
)

pytestmark = pytest.mark.unit

KEY = "hosts"
MODEL = f"omnimarket.nodes.node_host_reading_effect.overlay:{ModelHostReadingOverlay.__name__}"


def _entry(probe: str = "forwarder-roots") -> dict[str, JsonValue]:
    return {
        "name": "synthetic-forwarder-host",
        "scheduler": "systemd-user",
        "probes": [probe],
        "venv": "synthetic-venv",
        "environment": {"ONEX_LEDGER_HOST_NAME": "synthetic-forwarder-host"},
    }


def _record() -> dict[str, Any]:
    document: dict[str, JsonValue] = json.loads(
        overlay().model_dump_json(exclude_none=True)
    )
    return ModelOverlayStoreRecord(
        overlay_id=NODE_NAME,
        digest=document_digest(document),
        document=document,
        source_ref=f"{NODE_NAME}@abc123",
        loaded_by="loader",
        loaded_at=LIVE_LOADED_AT,
    ).model_dump(mode="json")


def _request(value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": NODE_NAME, "key": KEY, "value": value, "actor": ACTOR}
    )


def test_hosts_row_is_declared_for_the_node_overlay_model() -> None:
    rows = [
        row for row in contract()["settable_settings"] if row["overlay_id"] == NODE_NAME
    ]
    assert [(r["key"], r["path"], r["document_model"]) for r in rows] == [
        (KEY, "hosts", MODEL),
        ("document", "document", MODEL),
    ]
    assert rows[1]["whole_document"] is True
    assert rows[0]["loader_asserted"] is False


async def test_a_host_entry_with_the_forwarder_roots_probe_is_set_and_loads() -> None:
    handler, bus, _ = build({NODE_NAME: _record()})
    held = [h.model_dump(mode="json") for h in overlay().hosts]
    result = await handler.handle(_request([*held, _entry()]))
    assert result.setting_path == "hosts"
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    record = next(row for row in stored if row.get("overlay_id") == NODE_NAME)
    loaded = ModelHostReadingOverlay.model_validate(record["document"])
    host = loaded.host("synthetic-forwarder-host")
    assert host is not None
    assert [p.value for p in host.probes] == ["forwarder-roots"]


async def test_an_unknown_probe_is_refused_and_nothing_is_published() -> None:
    handler, bus, _ = build({NODE_NAME: _record()})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_request([_entry(probe="no-such-probe")]))
    assert bus.published == []


async def test_an_undeclared_key_of_the_overlay_stays_refused() -> None:
    handler, bus, _ = build({NODE_NAME: _record()})
    bad = ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": NODE_NAME, "key": "publish", "value": {}, "actor": ACTOR}
    )
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(bad)
    assert bus.published == []
