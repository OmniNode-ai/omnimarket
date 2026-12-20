# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The rows loader's overlay is a declared setting of the overlay setter (OMN-27896).

The branch-claim check's parity witness runs the rows loader as a subprocess. A pod holds no overlay file, so the loader raised
NodeOverlayNotFoundError, the witness was unreadable and the check posted did-not-run (failure) on every pull request. The loader
reads the settings store's record before any file, so the record is the one way a pod holds this overlay. Undeclared, the set raised
SettingNotDeclaredError and nothing could carry it.
"""

from __future__ import annotations

import json
from importlib import resources
from typing import Any

import pytest
import yaml

from omnimarket.models.ledger_rows_loader_overlay import ModelRowsLoaderOverlay
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, contract

pytestmark = pytest.mark.unit

LOADER = "node_ledger_rows_loader_effect"


def example() -> dict[str, Any]:
    text = (
        resources.files(f"omnimarket.nodes.{LOADER}")
        .joinpath("overlay.example.yaml")
        .read_text(encoding="utf-8")
    )
    loaded: dict[str, Any] = yaml.safe_load(text)
    return loaded


def req(value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": LOADER, "key": "loader", "value": value, "actor": ACTOR}
    )


def test_the_contract_declares_the_loader_overlay_as_a_whole_document() -> None:
    rows = [r for r in contract()["settable_settings"] if r["overlay_id"] == LOADER]
    assert [(r["key"], r["whole_document"]) for r in rows] == [("loader", True)]


async def test_the_first_set_creates_the_record_a_pod_reads() -> None:
    handler, bus, _ = build(live={})
    document = {**example(), "file_fallback_allowed": False}
    result = await handler.handle(req(document))
    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    loaded = ModelRowsLoaderOverlay.model_validate(record["document"])
    assert loaded.file_fallback_allowed is False
    assert loaded.journal_env == example()["journal_env"]


async def test_a_loader_document_without_its_required_key_writes_nothing() -> None:
    handler, bus, _ = build(live={})
    bad = {k: v for k, v in example().items() if k != "file_fallback_allowed"}
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(bad))
    assert bus.published == []
