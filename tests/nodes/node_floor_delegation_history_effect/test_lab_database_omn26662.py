# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The history reads the lab database where it now runs, and resolves the lane's settings store (OMN-26662)."""

from __future__ import annotations

import inspect
import json
from typing import Any

import pytest

from omnimarket.nodes.node_floor_delegation_history_effect.handlers import (
    handler_floor_delegation_history as handler,
)
from omnimarket.nodes.node_floor_delegation_history_effect.handlers.adapter_history_sources import (
    projection_script,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

from .support import OVERLAY, RT

pytestmark = pytest.mark.unit


def test_projection_is_read_by_the_declared_psql_command() -> None:
    script = projection_script(RT)
    assert script.splitlines()[1].startswith(f"{OVERLAY.database.psql_command} -X")
    assert "docker" not in script
    assert "BEGIN READ ONLY;" in script


class _Store:
    def __init__(self, document: dict[str, Any] | None) -> None:
        self.document = document

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        return None if self.document is None else {"document": self.document}


def test_a_process_that_declares_no_store_reads_the_lanes_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    def _lane(overlay_id: str, environ: object = None) -> tuple[_Store, bool]:
        asked.append(overlay_id)
        return _Store(OVERLAY.model_dump(mode="json")), True

    monkeypatch.setattr(handler, "resolve_declared_or_lane_store", _lane)
    runtime = handler.load_runtime(environ={})
    assert asked == ["node_floor_delegation_history_effect"]
    assert runtime.database == OVERLAY.database
    assert "store" in inspect.signature(handler.load_runtime).parameters


def _set_document(document: dict[str, Any]) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest(
        overlay_id="node_floor_delegation_history_effect",
        key="document",
        value=document,
        actor=ACTOR,
    )


async def test_the_first_record_can_be_set_and_is_what_the_history_reads() -> None:
    setter, bus, _ = build(live={})
    result = await setter.handle(_set_document(OVERLAY.model_dump(mode="json")))
    assert result.previous_present is False
    ((_, raw),) = bus.on(result.loaded_topic)
    stored = _Store(json.loads(raw)["document"])
    assert handler.load_runtime(store=stored, environ={}).database == OVERLAY.database


async def test_a_record_without_the_psql_command_is_refused() -> None:
    document = OVERLAY.model_dump(mode="json")
    del document["database"]["psql_command"]
    setter, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError, match="psql_command"):
        await setter.handle(_set_document(document))
    assert bus.published == []
