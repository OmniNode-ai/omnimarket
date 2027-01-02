# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The eviction subscription is declared, and the floor and fill marks come only from the stored policy (OMN-28934)."""

from __future__ import annotations

import copy
import importlib.util
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

import omnimarket.nodes
from omnimarket.models.model_host_disk_decision import ModelHostDiskPolicy
from tests.nodes.node_overlay_setting_set_effect.test_host_disk_cleaner_settings_omn28934 import (
    ORCHESTRATOR,
    POLICY,
    POLICY_DOCUMENT,
)

pytestmark = pytest.mark.unit

NODES = Path(omnimarket.nodes.__file__).parent
REQUESTED = "onex.cmd.omnimarket.host-disk-evict-requested.v1"


def _contract(node: str) -> dict[str, Any]:
    document: dict[str, Any] = yaml.safe_load(
        (NODES / node / "contract.yaml").read_text(encoding="utf-8")
    )
    return document


def test_the_eviction_command_the_orchestrator_publishes_has_a_declared_reader() -> (
    None
):
    assert REQUESTED in _contract(ORCHESTRATOR)["event_bus"]["publish_topics"]
    reader = _contract("node_lab_disk_watermark_effect")["runtime_dispatch"]
    assert reader["command_topic"] == REQUESTED
    assert importlib.util.find_spec(
        "omnimarket.nodes.node_lab_disk_watermark_effect.runtime_host_disk_evict"
    )


def test_the_orchestrator_and_the_policy_are_whole_documents_of_the_store() -> None:
    rows = yaml.safe_load(
        (NODES / "node_overlay_setting_set_effect" / "contract.yaml").read_text(
            encoding="utf-8"
        )
    )
    found: dict[str, dict[str, Any]] = {}
    pending: list[Any] = [rows]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            if item.get("overlay_id") in (ORCHESTRATOR, POLICY):
                found[item["overlay_id"]] = item
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
    assert sorted(found) == sorted([ORCHESTRATOR, POLICY])
    for row in found.values():
        assert row["whole_document"] is True
        # No loader asserts these records, so a set must not wait for a fresh assertion of them.
        assert row["loader_asserted"] is False
        assert row["first_document"] == {}


@pytest.mark.parametrize(
    ("block", "mark"),
    [
        ("defaults", "floor_free_bytes"),
        ("fill", "start_used_fraction"),
        ("fill", "fail_used_fraction"),
        ("fill", "large_folder_bytes"),
    ],
)
def test_no_floor_or_fill_mark_has_a_value_in_code(block: str, mark: str) -> None:
    document = copy.deepcopy(POLICY_DOCUMENT)
    ModelHostDiskPolicy.model_validate(document)
    del document[block][mark]
    with pytest.raises((ValidationError, ValueError), match=r"floor|Field required"):
        ModelHostDiskPolicy.model_validate(document)
