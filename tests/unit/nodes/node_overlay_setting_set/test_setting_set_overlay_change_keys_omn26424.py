# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every setting an open overlay change adds to a file has a declared key, so it can be set in the store (OMN-26424).

The pairs below are the top-level keys the overlay bootstrap-only check refuses on those changes; each must resolve to a
declaration, take a valid value and refuse one its document model refuses.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import JsonValue

from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
    load_settable_settings,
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

SCOPE = "broker_acls_pr_handoff_request_lab_logins"
FORWARD = "gateway_batch_ingest_cloud_dev_forward"
FORWARD_EXAMPLE: dict[str, JsonValue] = yaml.safe_load(
    (
        Path(__file__).resolve().parents[4]
        / "src/omnimarket/nodes/node_runtime_bus_forward_effect/overlay.example.yaml"
    ).read_text(encoding="utf-8")
)
PUBLIC_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIexample example-key"
SCOPE_DOCUMENT: dict[str, JsonValue] = {
    "scope": SCOPE,
    "ticket": "OMN-26424",
    "why": "a synthetic scope",
    "operator_ssh_target": "example-target",
    "operator_command": "example apply {declaration}",
    "declaration_path": "example/{scope}/overlay.yaml",
    "lane": "dev",
    "host": "example-broker",
    "compose_project": "example",
    "broker_container": "example-broker",
    "superuser_source_container": "example-broker",
    "principals": [
        {
            "principal": "User:example",
            "role": "a synthetic login",
            "grants": [
                {
                    "resource_type": "TOPIC",
                    "pattern": "LITERAL",
                    "name": "onex.cmd.omnimarket.example.v1",
                    "operation": "WRITE",
                }
            ],
        }
    ],
}

ADDED = (
    ("lab_hosts", "hosts"),
    ("lab_host_public_keys", "keys"),
    (SCOPE, "document"),
    ("arc_runs_on_omnibase_ci", "value"),
    ("arc_runs_on_omnibase_ci_mq", "value"),
    ("node_github_repo_write_effect", "repo_variables"),
    ("node_gateway_batch_ingest_effect", "topics"),
    (FORWARD, "allowed_topic_prefixes"),
    (FORWARD, "document"),
)


def request(overlay: str, key: str, value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": overlay, "key": key, "value": value, "actor": ACTOR}
    )


def stored(overlay: str, document: dict[str, JsonValue]) -> dict[str, dict[str, Any]]:
    record = ModelOverlayStoreRecord(
        overlay_id=overlay,
        digest=document_digest(document),
        document=document,
        source_ref=f"{overlay}@abc123",
        loaded_by="loader",
        loaded_at=LIVE_LOADED_AT,
    ).model_dump(mode="json")
    return {overlay: record}


async def written(
    live: dict[str, dict[str, Any]], overlay: str, key: str, value: JsonValue
) -> dict[str, Any]:
    handler, bus, _ = build(live=live)
    result = await handler.handle(request(overlay, key, value))
    ((_, raw),) = bus.on(result.loaded_topic)
    document: dict[str, Any] = json.loads(raw)["document"]
    return document


@pytest.mark.parametrize(("overlay", "key"), ADDED)
def test_every_added_setting_has_a_declared_key(overlay: str, key: str) -> None:
    specs = load_settable_settings(contract())
    assert any(s.overlay_id == overlay and s.resolve(key) for s in specs)


async def test_the_host_list_is_set_whole_and_the_rest_is_kept() -> None:
    live = {
        "registry_root_candidates": ["/srv/example"],
        "hosts": [{"name": "host-a", "target": "host-a"}],
    }
    hosts = [*live["hosts"], {"name": "host-b", "target": "host-b"}]
    document = await written(stored("lab_hosts", live), "lab_hosts", "hosts", hosts)
    assert document == {**live, "hosts": hosts}


@pytest.mark.parametrize(
    ("overlay", "key", "value", "expected"),
    [
        (
            "lab_host_public_keys",
            "keys",
            [PUBLIC_KEY],
            {"keys": [PUBLIC_KEY]},
        ),
        (SCOPE, "document", SCOPE_DOCUMENT, SCOPE_DOCUMENT),
        (
            "arc_runs_on_omnibase_ci",
            "value",
            ["example-label"],
            {"schema_version": 1, "value": ["example-label"]},
        ),
        (
            "arc_runs_on_omnibase_ci_mq",
            "value",
            ["example-label"],
            {"schema_version": 1, "value": ["example-label"]},
        ),
        (FORWARD, "document", FORWARD_EXAMPLE, FORWARD_EXAMPLE),
    ],
)
async def test_the_first_record_is_created_from_an_empty_store(
    overlay: str, key: str, value: JsonValue, expected: dict[str, JsonValue]
) -> None:
    assert await written({}, overlay, key, value) == expected


async def test_the_allowed_prefixes_are_set_on_a_held_record() -> None:
    prefixes = ["onex.evt.omnimarket.example."]
    document = await written(
        stored(FORWARD, FORWARD_EXAMPLE), FORWARD, "allowed_topic_prefixes", prefixes
    )
    assert document == {**FORWARD_EXAMPLE, "allowed_topic_prefixes": prefixes}


@pytest.mark.parametrize(
    ("overlay", "key", "value"),
    [
        ("lab_host_public_keys", "keys", ["not a key"]),
        (SCOPE, "document", {**SCOPE_DOCUMENT, "principals": []}),
        ("arc_runs_on_omnibase_ci", "value", "example-label"),
        (FORWARD, "allowed_topic_prefixes", ["onex.evt.example.v1"]),
    ],
)
async def test_a_value_the_model_refuses_writes_nothing(
    overlay: str, key: str, value: JsonValue
) -> None:
    live = stored(FORWARD, FORWARD_EXAMPLE) if overlay == FORWARD else {}
    handler, bus, _ = build(live=live)
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(request(overlay, key, value))
    assert bus.published == []
