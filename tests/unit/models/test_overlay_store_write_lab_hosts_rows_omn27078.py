# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A write of the lab_hosts overlay refuses a row with no name or no target before the store holds it (OMN-27078).

The 00:52Z projection of 2026-12-11 stored the two retired hosts as stub rows, a name and a cap with no target, and every
lab host reader failed on ``KeyError: 'target'``. A removed host is dropped from the table, never written as a stub.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import JsonValue, ValidationError

from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.models.overlay_store import ModelOverlayStoreWrite, document_digest

pytestmark = pytest.mark.unit

WHOLE_ROWS: list[JsonValue] = [
    {"name": "host-a", "target": "host-a", "cap": 12},
    {"name": "host-b", "target": "lab-b"},
]
# The rows the 00:52Z projection stored for the retired hosts.
STUB_ROWS: list[JsonValue] = [
    {"name": "retired-a", "cap": 0},
    {"name": "retired-b", "cap": 0},
]


def _write(hosts: list[JsonValue], overlay_id: str = "lab_hosts") -> dict[str, Any]:
    document: dict[str, JsonValue] = {
        "registry_root_candidates": ["$OMNI_HOME"],
        "hosts": hosts,
    }
    return {
        "overlay_id": overlay_id,
        "digest": document_digest(document),
        "document": document,
        "source_ref": f"{overlay_id}@2f333f49",
        "loaded_by": "loader",
        "loaded_at": datetime(2026, 12, 11, 0, 52, tzinfo=UTC),
    }


def test_a_table_of_whole_rows_is_written() -> None:
    assert ModelOverlayStoreWrite.model_validate(_write(WHOLE_ROWS)).document["hosts"]


def test_the_stub_rows_of_the_0052z_projection_are_refused() -> None:
    with pytest.raises(ValidationError, match=r"retired-a.*target"):
        ModelOverlayStoreWrite.model_validate(_write([*WHOLE_ROWS, *STUB_ROWS]))


@pytest.mark.parametrize(
    "row",
    [
        {"target": "host-c"},
        {"name": "", "target": "host-c"},
        {"name": "host-c", "target": ""},
    ],
)
def test_a_row_with_no_name_or_no_target_is_refused(row: JsonValue) -> None:
    with pytest.raises(ValidationError, match="lab_hosts"):
        ModelOverlayStoreWrite.model_validate(_write([*WHOLE_ROWS, row]))


def test_a_row_that_is_not_a_mapping_is_refused() -> None:
    with pytest.raises(ValidationError, match="not a mapping"):
        ModelOverlayStoreWrite.model_validate(_write([*WHOLE_ROWS, "host-c"]))


def test_a_hosts_value_that_is_not_a_list_is_refused() -> None:
    body = _write([])
    body["document"]["hosts"] = {"host-a": {"target": "host-a"}}
    body["digest"] = document_digest(body["document"])
    with pytest.raises(ValidationError, match="not a list"):
        ModelOverlayStoreWrite.model_validate(body)


def test_another_overlay_is_not_judged_by_the_host_row_rule() -> None:
    assert ModelOverlayStoreWrite.model_validate(_write(STUB_ROWS, "other_overlay"))


async def test_a_refused_table_leaves_the_store_as_it_was() -> None:
    store = InMemoryOverlayStore()
    first = ModelOverlayStoreWrite.model_validate(_write(WHOLE_ROWS))
    await store.apply_write(first)
    with pytest.raises(ValidationError):
        ModelOverlayStoreWrite.model_validate(_write([*WHOLE_ROWS, *STUB_ROWS]))
    held = await store.read_current("lab_hosts")
    assert held is not None
    assert held["document"] == first.document
