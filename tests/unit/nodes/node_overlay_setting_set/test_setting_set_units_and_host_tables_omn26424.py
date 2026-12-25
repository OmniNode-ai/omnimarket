# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The setter declares a net unit, the host drift declaration and the ledger rows loader hosts (OMN-26424).

With these keys undeclared a set was refused, so a change that adds a unit or takes a host out could not be written to
the settings store.
"""

from __future__ import annotations

import json

import pytest
from pydantic import JsonValue

from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import (
    ACTOR,
    build,
    contract,
    live_record,
)

pytestmark = pytest.mark.unit

# ---------------------------------------------------------------------------
# (1) node_host_installer_net_units / units.{name}
# ---------------------------------------------------------------------------
OVERLAY_UNITS = "node_host_installer_net_units"
KEY_UNITS = "units.llamacpp-muse"

EXISTING_UNITS_RECORD = {
    "schema": "host_net_units.v1",
    "units": {
        "a": {
            "kind": "systemd-system-service",
            "hosts": ["h1"],
        }
    },
}

VALID_UNIT = {
    "kind": "systemd-system-service",
    "hosts": ["host-a", "host-b"],
}


def req_units(key: str, value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_UNITS, "key": key, "value": value, "actor": ACTOR}
    )


def stored_units() -> dict[str, dict[str, object]]:
    record = live_record(EXISTING_UNITS_RECORD)
    record["overlay_id"] = OVERLAY_UNITS
    return {OVERLAY_UNITS: record}


def test_contract_declares_units_key_for_net_units_overlay() -> None:
    keys = [
        row["key"]
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_UNITS
    ]
    assert "units.{name}" in keys


async def test_setting_unit_stores_at_document_units_name() -> None:
    handler, bus, _ = build(live=stored_units())
    result = await handler.handle(req_units(KEY_UNITS, VALID_UNIT))
    assert result.setting_path == "units/llamacpp-muse"
    row = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert row["document"]["units"]["llamacpp-muse"]["kind"] == "systemd-system-service"
    assert row["document"]["units"]["llamacpp-muse"]["hosts"] == ["host-a", "host-b"]


async def test_unit_without_hosts_is_refused() -> None:
    handler, bus, _ = build(live=stored_units())
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req_units(KEY_UNITS, {"kind": "systemd-system-service"}))
    assert bus.published == []


async def test_unit_with_empty_hosts_list_is_refused() -> None:
    handler, bus, _ = build(live=stored_units())
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(
            req_units(KEY_UNITS, {"kind": "systemd-system-service", "hosts": []})
        )
    assert bus.published == []


async def test_unit_without_kind_is_refused() -> None:
    handler, bus, _ = build(live=stored_units())
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req_units(KEY_UNITS, {"hosts": ["host-a"]}))
    assert bus.published == []


async def test_existing_unit_a_is_preserved_when_setting_llamacpp_muse() -> None:
    handler, bus, _ = build(live=stored_units())
    result = await handler.handle(req_units(KEY_UNITS, VALID_UNIT))
    row = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert "a" in row["document"]["units"]
    assert row["document"]["units"]["a"]["kind"] == "systemd-system-service"
    assert row["document"]["units"]["a"]["hosts"] == ["h1"]
    assert "llamacpp-muse" in row["document"]["units"]


# ---------------------------------------------------------------------------
# (2) host_drift_declaration / document
# ---------------------------------------------------------------------------
OVERLAY_DRIFT = "host_drift_declaration"
KEY_DRIFT = "document"

VALID_DRIFT_DOC = {
    "unit": "llamacpp-muse",
    "manifest": "manifest-v2.yaml",
    "installer": "install.sh",
    "ticket": "TICKET-42",
    "plist_dir": "/etc/llamacpp",
    "hosts": [
        {"id": "h1", "hostnames": ["host-a", "host-a.local"]},
        {"id": "h2", "hostnames": ["host-b"]},
    ],
}


def req_drift(key: str, value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_DRIFT, "key": key, "value": value, "actor": ACTOR}
    )


def test_contract_declares_document_key_for_drift_overlay() -> None:
    keys = [
        row["key"]
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_DRIFT
    ]
    assert KEY_DRIFT in keys


async def test_setting_drift_document_stores_full_payload() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(req_drift(KEY_DRIFT, VALID_DRIFT_DOC))
    assert result.setting_path == "document"
    row = json.loads(bus.on(result.loaded_topic)[-1][1])
    doc = row["document"]
    assert doc["unit"] == "llamacpp-muse"
    assert doc["manifest"] == "manifest-v2.yaml"
    assert doc["installer"] == "install.sh"
    assert doc["ticket"] == "TICKET-42"
    assert doc["plist_dir"] == "/etc/llamacpp"
    assert len(doc["hosts"]) == 2
    assert doc["hosts"][0]["id"] == "h1"


async def test_drift_document_missing_unit_is_refused() -> None:
    handler, bus, _ = build(live={})
    incomplete = {k: v for k, v in VALID_DRIFT_DOC.items() if k != "unit"}
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req_drift(KEY_DRIFT, incomplete))
    assert bus.published == []


async def test_drift_document_host_without_id_is_refused() -> None:
    handler, bus, _ = build(live={})
    bad_doc = {
        **VALID_DRIFT_DOC,
        "hosts": [{"hostnames": ["host-a"]}],
    }
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req_drift(KEY_DRIFT, bad_doc))
    assert bus.published == []


async def test_drift_document_host_without_hostnames_is_refused() -> None:
    handler, bus, _ = build(live={})
    bad_doc = {
        **VALID_DRIFT_DOC,
        "hosts": [{"id": "h1"}],
    }
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req_drift(KEY_DRIFT, bad_doc))
    assert bus.published == []


async def test_undeclared_key_on_drift_overlay_is_refused() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(req_drift("other", {}))
    assert bus.published == []


# ---------------------------------------------------------------------------
# (3) ledger_rows_loader_hosts / document
# ---------------------------------------------------------------------------
OVERLAY_LEDGER = "ledger_rows_loader_hosts"
KEY_LEDGER = "document"

VALID_LEDGER_DOC = {
    "schema_version": "ledger_rows_loader_hosts.v1",
    "timeout_seconds": 120,
    "hosts": [
        {"host": "host-a", "command": ["fetch-ledger", "--timeout=120"]},
        {"host": "host-b", "command": ["fetch-ledger"]},
    ],
}


def req_ledger(key: str, value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_LEDGER, "key": key, "value": value, "actor": ACTOR}
    )


def test_contract_declares_document_key_for_ledger_overlay() -> None:
    keys = [
        row["key"]
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_LEDGER
    ]
    assert KEY_LEDGER in keys


async def test_setting_ledger_document_stores_full_payload() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(req_ledger(KEY_LEDGER, VALID_LEDGER_DOC))
    assert result.setting_path == "document"
    row = json.loads(bus.on(result.loaded_topic)[-1][1])
    doc = row["document"]
    assert doc["schema_version"] == "ledger_rows_loader_hosts.v1"
    assert doc["timeout_seconds"] == 120
    assert len(doc["hosts"]) == 2
    assert doc["hosts"][0]["host"] == "host-a"
    assert doc["hosts"][0]["command"] == ["fetch-ledger", "--timeout=120"]


async def test_ledger_document_wrong_schema_version_is_refused() -> None:
    handler, bus, _ = build(live={})
    bad_doc = {
        **VALID_LEDGER_DOC,
        "schema_version": "wrong.v99",
    }
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req_ledger(KEY_LEDGER, bad_doc))
    assert bus.published == []


async def test_ledger_document_missing_hosts_is_refused() -> None:
    handler, bus, _ = build(live={})
    incomplete = {k: v for k, v in VALID_LEDGER_DOC.items() if k != "hosts"}
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req_ledger(KEY_LEDGER, incomplete))
    assert bus.published == []


async def test_ledger_document_host_without_command_is_refused() -> None:
    handler, bus, _ = build(live={})
    bad_doc = {
        **VALID_LEDGER_DOC,
        "hosts": [{"host": "host-a"}],
    }
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req_ledger(KEY_LEDGER, bad_doc))
    assert bus.published == []


async def test_ledger_document_negative_timeout_is_refused() -> None:
    handler, bus, _ = build(live={})
    bad_doc = {
        **VALID_LEDGER_DOC,
        "timeout_seconds": -1,
    }
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req_ledger(KEY_LEDGER, bad_doc))
    assert bus.published == []


async def test_undeclared_key_on_ledger_overlay_is_refused() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(req_ledger("other", {}))
    assert bus.published == []
