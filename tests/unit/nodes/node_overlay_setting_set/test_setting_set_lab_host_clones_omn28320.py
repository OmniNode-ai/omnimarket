# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lab host's clones are a declared setting: ``hosts.{name}.clones`` on the lab_hosts overlay is set through the store (OMN-28320).

The ``hosts`` list is addressed by each row's name, so the set puts the value on that host's row and on no other, and a clone entry
the host row refuses (missing, unknown or empty fields, or a value that is not a list) is refused with nothing written.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import JsonValue

from omnimarket.handlers.overlay_keys import resolve_lab_hosts_table
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingParentMissingError,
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
PATH = "hosts/[name=pool-b]/clones"
GOOD_CLONES: list[dict[str, str]] = [
    {"repo": "omnimarket", "ref": "main", "path": "lab"},
    {"repo": "omnimarket-tools", "ref": "v1.2.3", "path": "tools"},
]


def hosts_document() -> dict[str, JsonValue]:
    return {
        "registry_root_candidates": ["/srv/lab/registry"],
        "hosts": [
            {"name": "pool-a", "target": "pool-a", "cap": 12, "cores": 24},
            {"name": "pool-b", "target": "pool-b", "cap": 7, "cores": 16},
            {"name": "pool-c", "target": "pool-c"},
        ],
    }


def hosts_record() -> dict[str, Any]:
    document = hosts_document()
    return ModelOverlayStoreRecord(
        overlay_id=OVERLAY_ID,
        digest=document_digest(document),
        document=document,
        source_ref=f"{OVERLAY_ID}@abc123",
        loaded_by="loader",
        loaded_at=LIVE_LOADED_AT,
    ).model_dump(mode="json")


def request(key: str, value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": key, "value": value, "actor": ACTOR}
    )


def stored_record(bus: Any) -> dict[str, Any]:
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    return next(row for row in stored if row.get("overlay_id") == OVERLAY_ID)


def test_lab_host_clones_contract_declares_the_row() -> None:
    rows = [
        row
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID and row["key"] == "hosts.{name}.clones"
    ]
    assert [(r["key"], r["path"], r["document_model"]) for r in rows] == [
        ("hosts.{name}.clones", "hosts/[name={name}]/clones", MODEL)
    ]


async def test_lab_host_clones_good_list_is_stored_on_that_hosts_row_only() -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    result = await handler.handle(request("hosts.pool-b.clones", GOOD_CLONES))
    assert result.setting_path == PATH
    record = stored_record(bus)
    assert record["document"]["hosts"] == [
        {"name": "pool-a", "target": "pool-a", "cap": 12, "cores": 24},
        {
            "name": "pool-b",
            "target": "pool-b",
            "cap": 7,
            "cores": 16,
            "clones": GOOD_CLONES,
        },
        {"name": "pool-c", "target": "pool-c"},
    ]
    assert record["operator_paths"] == [PATH]


async def test_lab_host_clones_stored_document_round_trips_through_resolve_lab_hosts_table(
    tmp_path: Path,
) -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    await handler.handle(request("hosts.pool-b.clones", GOOD_CLONES))
    document = stored_record(bus)["document"]
    file = tmp_path / "lab_hosts.yaml"
    file.write_text(yaml.safe_dump(document), encoding="utf-8")

    table = resolve_lab_hosts_table({"ONEX_LAB_RUN_HOSTS": str(file)})

    assert isinstance(table.hosts, tuple)
    hosts_by_name = {host.name: host for host in table.hosts}
    assert hosts_by_name["pool-b"].cap == 7
    assert hosts_by_name["pool-b"].cores == 16
    assert [
        (clone.repo, clone.ref, clone.path) for clone in hosts_by_name["pool-b"].clones
    ] == [(clone["repo"], clone["ref"], clone["path"]) for clone in GOOD_CLONES]
    assert list(hosts_by_name["pool-a"].clones) == []
    assert list(hosts_by_name["pool-c"].clones) == []


@pytest.mark.parametrize(
    "value",
    [
        [{"ref": "main", "path": "lab"}],
        [{"repo": "omnimarket", "path": "lab"}],
        [{"repo": "omnimarket", "ref": "main"}],
        [{"repo": "omnimarket", "ref": "main", "path": "lab", "extra": "x"}],
        [{"repo": "", "ref": "main", "path": "lab"}],
        [{"repo": "omnimarket", "ref": "", "path": "lab"}],
        [{"repo": "omnimarket", "ref": "main", "path": ""}],
        ["omnimarket"],
        [42],
        {"repo": "omnimarket", "ref": "main", "path": "lab"},
        "omnimarket",
        4,
        True,
        None,
    ],
)
async def test_lab_host_clones_invalid_value_is_refused_and_nothing_is_written(
    value: JsonValue,
) -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(request("hosts.pool-b.clones", value))
    assert bus.published == []


@pytest.mark.parametrize(
    "bad_entry",
    [
        {"ref": "main", "path": "lab"},
        {"repo": "omnimarket", "path": "lab"},
        {"repo": "omnimarket", "ref": "main"},
        {"repo": "omnimarket", "ref": "main", "path": "lab", "extra": "x"},
        {"repo": "", "ref": "main", "path": "lab"},
        {"repo": "omnimarket", "ref": "", "path": "lab"},
        {"repo": "omnimarket", "ref": "main", "path": ""},
    ],
)
async def test_lab_host_clones_bad_entry_after_a_good_one_is_refused_and_nothing_is_written(
    bad_entry: dict[str, str],
) -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(
            request("hosts.pool-b.clones", [GOOD_CLONES[0], bad_entry])
        )
    assert bus.published == []


async def test_lab_host_clones_unknown_host_is_refused_and_not_added() -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    with pytest.raises(SettingParentMissingError):
        await handler.handle(request("hosts.pool-z.clones", GOOD_CLONES))
    assert bus.published == []
