# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ledger reader's moved_readers and the auth provision document are declared settings (OMN-27759).

The overlay home's bootstrap-only check refuses a new operational key in an overlay file, so a new reader name
(lane-pr-open) and the auth provision node's dev URLs can only reach a runtime through the settings store. Undeclared, the
set raised SettingNotDeclaredError and nothing could carry them.
"""

from __future__ import annotations

import json
from importlib import resources
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_auth_provision_effect.overlay import (
    ModelAuthProvisionOverlay,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    OverlayNotInStoreError,
    SettingNotDeclaredError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_work_ledger_reader_effect.models import ModelReaderOverlay
from tests.unit.nodes.node_overlay_setting_set.support import (
    ACTOR,
    build,
    contract,
    live_record,
)

pytestmark = pytest.mark.unit

READER = "node_work_ledger_reader_effect"
AUTH = "node_auth_provision_effect"


def example(node: str) -> dict[str, Any]:
    text = (
        resources.files(f"omnimarket.nodes.{node}")
        .joinpath("overlay.example.yaml")
        .read_text(encoding="utf-8")
    )
    loaded: dict[str, Any] = yaml.safe_load(text)
    return loaded


def req(overlay: str, key: str, value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": overlay, "key": key, "value": value, "actor": ACTOR}
    )


def reader_live() -> dict[str, Any]:
    record = live_record(example(READER), source_ref=f"{READER}@store-first-record")
    record["overlay_id"] = READER
    return {READER: record}


def test_the_contract_declares_moved_readers_and_the_auth_provision_keys() -> None:
    rows = {(r["overlay_id"], r["key"]) for r in contract()["settable_settings"]}
    assert (READER, "moved_readers") in rows
    assert {
        (AUTH, "provision"),
        (AUTH, "identity.jwks_url"),
        (AUTH, "identity.issuer"),
        (AUTH, "keycloak.admin_base_url"),
    } <= rows


async def test_a_set_of_moved_readers_adds_a_name_and_keeps_the_rest_of_the_document() -> (
    None
):
    handler, bus, _ = build(live=reader_live())
    names = [*example(READER)["moved_readers"], "lane-pr-open"]
    result = await handler.handle(req(READER, "moved_readers", names))
    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    loaded = ModelReaderOverlay.model_validate(record["document"])
    assert "lane-pr-open" in loaded.moved_readers
    assert record["document"]["route"] == example(READER)["route"]


async def test_moved_readers_on_an_empty_store_writes_nothing() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(OverlayNotInStoreError):
        await handler.handle(req(READER, "moved_readers", ["lane-pr-open"]))
    assert bus.published == []


async def test_moved_readers_that_is_not_a_list_of_names_writes_nothing() -> None:
    handler, bus, _ = build(live=reader_live())
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(READER, "moved_readers", {"lane-pr-open": True}))
    assert bus.published == []


async def test_the_first_provision_set_creates_the_record_the_mount_reads() -> None:
    handler, bus, _ = build(live={})
    document = example(AUTH)
    result = await handler.handle(req(AUTH, "provision", document))
    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    loaded = ModelAuthProvisionOverlay.model_validate(record["document"])
    assert loaded.keycloak.admin_base_url == document["keycloak"]["admin_base_url"]


async def test_a_provision_document_without_the_keycloak_block_writes_nothing() -> None:
    handler, bus, _ = build(live={})
    bad = {k: v for k, v in example(AUTH).items() if k != "keycloak"}
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(AUTH, "provision", bad))
    assert bus.published == []


async def test_one_url_key_moves_one_address() -> None:
    record = live_record(example(AUTH), source_ref=f"{AUTH}@store-first-record")
    record["overlay_id"] = AUTH
    handler, bus, _ = build(live={AUTH: record})
    url = "http://keycloak:8080"
    result = await handler.handle(req(AUTH, "keycloak.admin_base_url", url))
    written = json.loads(bus.on(result.loaded_topic)[-1][1])["document"]
    assert written["keycloak"]["admin_base_url"] == url
    assert written["identity"] == example(AUTH)["identity"]


async def test_a_secret_value_key_of_the_auth_document_is_not_declared() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(
            req(AUTH, "keycloak.admin_client_secret_secret", "keycloak.admin")
        )
    assert bus.published == []
