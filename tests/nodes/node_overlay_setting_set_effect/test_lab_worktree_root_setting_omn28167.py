# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lab host's worktree root is a declared setting on the lab_hosts overlay (OMN-28167).

The ``hosts`` list is addressed by each row's name, so the set puts the value on that host's row and on no other.
A value that does not end in ``/omni_worktrees`` is refused with nothing written, and a remove takes the field
back off that host's row only.
"""

from __future__ import annotations

import json
from typing import Any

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

OVERLAY_ID = "lab_hosts"
MODEL = "omnimarket.models.overlay_keys.model_overlay_documents:ModelLabHostsOverlay"
WORKTREE_ROOT_PATH = "hosts/[name=host-b]/lab_worktree_root"


def hosts_document() -> dict[str, JsonValue]:
    return {
        "registry_root_candidates": ["/srv/lab/registry"],
        "hosts": [
            {"name": "host-a", "target": "host-a", "cap": 12, "cores": 24},
            {"name": "host-b", "target": "host-b", "cap": 7, "cores": 16},
            {"name": "host-c", "target": "host-c"},
        ],
    }


def hosts_record(document: dict[str, JsonValue] | None = None) -> dict[str, Any]:
    doc = hosts_document() if document is None else document
    return ModelOverlayStoreRecord(
        overlay_id=OVERLAY_ID,
        digest=document_digest(doc),
        document=doc,
        source_ref=f"{OVERLAY_ID}@abc123",
        loaded_by="loader",
        loaded_at=LIVE_LOADED_AT,
    ).model_dump(mode="json")


def request(key: str, value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": key, "value": value, "actor": ACTOR}
    )


def remove_request(key: str) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": key, "remove": True, "actor": ACTOR}
    )


def stored_record(bus: Any) -> dict[str, Any]:
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    return next(row for row in stored if row.get("overlay_id") == OVERLAY_ID)


def test_the_contract_declares_the_lab_worktree_root_row() -> None:
    rows = [
        row
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID
        and row["key"] == "hosts.{name}.lab_worktree_root"
    ]
    assert [(r["key"], r["path"], r["document_model"]) for r in rows] == [
        (
            "hosts.{name}.lab_worktree_root",
            "hosts/[name={name}]/lab_worktree_root",
            MODEL,
        ),
    ]


async def test_lab_worktree_root_is_set_on_that_hosts_row_only() -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    result = await handler.handle(
        request("hosts.host-b.lab_worktree_root", "/data/lab/omni_worktrees")
    )
    assert result.setting_path == WORKTREE_ROOT_PATH
    record = stored_record(bus)
    assert record["document"]["hosts"] == [
        {"name": "host-a", "target": "host-a", "cap": 12, "cores": 24},
        {
            "name": "host-b",
            "target": "host-b",
            "cap": 7,
            "cores": 16,
            "lab_worktree_root": "/data/lab/omni_worktrees",
        },
        {"name": "host-c", "target": "host-c"},
    ]
    assert record["operator_paths"] == [WORKTREE_ROOT_PATH]


async def test_lab_worktree_root_can_be_removed_from_that_hosts_row_only() -> None:
    document = hosts_document()
    document["hosts"][1]["lab_worktree_root"] = "/data/lab/omni_worktrees"
    handler, bus, _ = build({OVERLAY_ID: hosts_record(document)})
    result = await handler.handle(remove_request("hosts.host-b.lab_worktree_root"))
    assert result.setting_path == WORKTREE_ROOT_PATH
    record = stored_record(bus)
    assert record["document"]["hosts"] == [
        {"name": "host-a", "target": "host-a", "cap": 12, "cores": 24},
        {"name": "host-b", "target": "host-b", "cap": 7, "cores": 16},
        {"name": "host-c", "target": "host-c"},
    ]
    assert "lab_worktree_root" not in record["document"]["hosts"][1]


@pytest.mark.parametrize(
    "key", ["hosts.host-b.unit_slots", "hosts.host-b.lab_worktree_rootx"]
)
async def test_undeclared_lab_worktree_root_neighbours_are_refused(key: str) -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(request(key, "/data/lab/omni_worktrees"))
    assert bus.published == []


@pytest.mark.parametrize(
    "value",
    [
        "/data/lab",
        "/data/lab/omni_worktreesx",
        "omni_worktrees",
        "./omni_worktrees",
        "",
    ],
)
async def test_a_lab_worktree_root_not_ending_in_omni_worktrees_is_refused(
    value: JsonValue,
) -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    with pytest.raises(SettingValueInvalidError, match="lab_worktree_root"):
        await handler.handle(request("hosts.host-b.lab_worktree_root", value))
    assert bus.published == []
