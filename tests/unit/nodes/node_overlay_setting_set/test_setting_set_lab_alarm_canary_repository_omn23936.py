# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The repository the delegation chain canary alarm reads is a setting: set in the store, it wins over the overlay file (OMN-23936)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
import yaml

import omnimarket.nodes.node_lab_alarm as lab_alarm_package
from omnimarket.handlers import node_overlay_reader
from omnimarket.nodes.node_lab_alarm.overlay import NODE_NAME, load_overlay
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

EXAMPLE = Path(lab_alarm_package.__file__).with_name("overlay.example.yaml")
KEY = "delegation_chain_canary.repository"
OLD = "example-org/example-repo"
NEW = "example-org/private-estate"


def _document() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    assert loaded["delegation_chain_canary"]["repository"] == OLD
    return loaded


def _request(key: str, value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": NODE_NAME, "key": key, "value": value, "actor": ACTOR}
    )


def test_canary_repository_setting_wins_over_the_overlay_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = _document()
    file = tmp_path / NODE_NAME / "overlay.yaml"
    file.parent.mkdir()
    file.write_text(yaml.safe_dump(document), encoding="utf-8")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))
    handler, _bus, store = build(live={})

    async def _set() -> None:
        await handler.handle(_request("document", document))
        await handler.handle(_request(KEY, NEW))

    asyncio.run(_set())
    monkeypatch.setattr(node_overlay_reader, "_declared_store", lambda *_a, **_k: store)

    loaded = load_overlay()
    assert loaded.delegation_chain_canary is not None
    assert loaded.delegation_chain_canary.repository == NEW
    # Only the repository moved: every other setting of the alarm is the one the file held.
    before = document | {
        "delegation_chain_canary": document["delegation_chain_canary"]
        | {"repository": NEW}
    }
    assert loaded == type(loaded).model_validate(before)


def test_canary_repository_setting_refuses_an_empty_repository() -> None:
    handler, bus, _store = build(live={})

    async def _set() -> int:
        await handler.handle(_request("document", _document()))
        published = len(bus.published)
        with pytest.raises(SettingValueInvalidError):
            await handler.handle(_request(KEY, ""))
        return published

    assert asyncio.run(_set()) == len(bus.published)
