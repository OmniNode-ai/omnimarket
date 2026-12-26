# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The alarm delivery reads its fallback route from the settings store and the setter declares the key (OMN-28167).

Exemplar followed: test_p0_checks_setting_omn28115.py (the contract row, then the handler over the loopback store).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    NodeOverlayStoreUnansweredError,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import load_overlay
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, contract

pytestmark = pytest.mark.unit

_EXAMPLE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_lab_alarm_deliver_effect/overlay.example.yaml"
)
_RECORD = "node_lab_alarm_deliver_fallback"
_KEY = "fallback_route"
_MODEL = (
    "omnimarket.nodes.node_lab_alarm_deliver_effect.overlay:"
    "ModelDeliveryFallbackSettings"
)
_ROUTE = {
    "lane": "example-store-lane",
    "ticket": "OMN-4",
    "text_template": "{condition} {subject} {detail} {failure}",
}


class _Store:
    """The two records the delivery reads; a missing one reads as absent."""

    def __init__(self, records: Mapping[str, object], *, down: str = "") -> None:
        self.records = records
        self.down = down

    async def read_current(self, overlay_id: str) -> Mapping[str, Any] | None:
        if overlay_id == self.down:
            raise ConnectionError("synthetic")
        document = self.records.get(overlay_id)
        return None if document is None else {"document": document}


def _environ(tmp_path: Path) -> dict[str, str]:
    folder = tmp_path / "node_lab_alarm_deliver_effect"
    folder.mkdir()
    (folder / "overlay.yaml").write_text(
        _EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8"
    )
    return {"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path), "HOME": str(tmp_path)}


def test_setter_declares_the_fallback_route_key() -> None:
    rows = [
        (row["key"], row["path"], row["document_model"])
        for row in contract()["settable_settings"]
        if row["overlay_id"] == _RECORD
    ]
    assert rows == [(_KEY, _KEY, _MODEL)]


async def test_a_set_on_an_empty_store_writes_the_record_the_delivery_reads(
    tmp_path: Path,
) -> None:
    handler, bus, _ = build({})
    await handler.handle(
        ModelOverlaySettingSetRequest.model_validate(
            {"overlay_id": _RECORD, "key": _KEY, "value": _ROUTE, "actor": ACTOR}
        )
    )
    written = [json.loads(value) for _topic, _key, value in bus.published]
    document = next(r for r in written if r.get("overlay_id") == _RECORD)["document"]

    overlay = load_overlay(_environ(tmp_path), store=_Store({_RECORD: document}))

    assert overlay.fallback_route is not None
    assert overlay.fallback_route.lane == "example-store-lane"
    assert overlay.channel.category == "lab-alarm"


def test_the_stored_route_wins_over_the_documents(tmp_path: Path) -> None:
    environ = _environ(tmp_path)
    path = tmp_path / "node_lab_alarm_deliver_effect" / "overlay.yaml"
    route = {**_ROUTE, "lane": "example-file-lane"}
    path.write_text(
        path.read_text(encoding="utf-8") + f"\nfallback_route: {json.dumps(route)}\n",
        encoding="utf-8",
    )

    stored = load_overlay(environ, store=_Store({_RECORD: {_KEY: _ROUTE}}))
    unstored = load_overlay(environ, store=_Store({}))

    assert stored.fallback_route is not None
    assert stored.fallback_route.lane == "example-store-lane"
    assert unstored.fallback_route is not None
    assert unstored.fallback_route.lane == "example-file-lane"


def test_no_record_and_no_route_leaves_none(tmp_path: Path) -> None:
    assert load_overlay(_environ(tmp_path), store=_Store({})).fallback_route is None


def test_a_store_that_does_not_answer_is_not_read_as_no_route(tmp_path: Path) -> None:
    with pytest.raises(NodeOverlayStoreUnansweredError):
        load_overlay(_environ(tmp_path), store=_Store({}, down=_RECORD))


def test_an_invalid_stored_route_is_refused(tmp_path: Path) -> None:
    store = _Store({_RECORD: {_KEY: {**_ROUTE, "text_template": "no placeholders"}}})
    with pytest.raises(NodeOverlayError):
        load_overlay(_environ(tmp_path), store=store)
