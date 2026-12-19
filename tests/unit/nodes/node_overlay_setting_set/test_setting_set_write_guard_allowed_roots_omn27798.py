# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The approved-folder write guard's four root lists are a settable setting (OMN-27798).

Exemplar followed: test_setting_set_first_record.py (the whole-document gateway row: the contract row, then the handler over the
loopback store).
"""

from __future__ import annotations

import json

import pytest

from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, contract

pytestmark = pytest.mark.unit

OVERLAY = "write_guard_allowed_roots"
DOCUMENT = {
    "registry_roots": ["omni_worktrees", ".claude_scratch", ".onex_state"],
    "parent_roots": ["sibling_repo/worktrees"],
    "home_roots": [".claude", ".cache", "Downloads"],
    "absolute_roots": ["/tmp", "/data/lab-run"],
}


def req(value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": "roots", "value": value, "actor": ACTOR}
    )


def test_write_guard_roots_declared_row_is_the_whole_document() -> None:
    rows = [r for r in contract()["settable_settings"] if r["overlay_id"] == OVERLAY]
    assert [
        (r["key"], r.get("whole_document"), r.get("first_document")) for r in rows
    ] == [("roots", True, {})]


async def test_write_guard_roots_first_set_creates_the_record() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(req(DOCUMENT))
    assert result.previous_present is False
    ((_, raw),) = bus.on(result.loaded_topic)
    assert json.loads(raw)["document"] == DOCUMENT


async def test_write_guard_roots_second_set_replaces_the_document() -> None:
    handler, _, _ = build(live={})
    await handler.handle(req(DOCUMENT))
    narrowed = {**DOCUMENT, "home_roots": [".claude"]}
    second = await handler.handle(req(narrowed))
    assert second.previous_present is True
    assert second.previous_value == DOCUMENT


@pytest.mark.parametrize(
    "bad",
    [
        {k: v for k, v in DOCUMENT.items() if k != "home_roots"},
        {**DOCUMENT, "extra_roots": []},
        {**DOCUMENT, "home_roots": [""]},
        {**DOCUMENT, "home_roots": ["."]},
        {**DOCUMENT, "home_roots": ["../Documents"]},
        {**DOCUMENT, "registry_roots": ["/etc"]},
        {**DOCUMENT, "absolute_roots": ["tmp"]},
        {**DOCUMENT, "absolute_roots": ["/"]},
        {**DOCUMENT, "absolute_roots": ["/tmp/../etc"]},
        {**DOCUMENT, "home_roots": "Downloads"},
        {**DOCUMENT, "home_roots": [5]},
    ],
)
async def test_write_guard_roots_invalid_document_is_refused_with_nothing_written(
    bad: dict[str, object],
) -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(bad))
    assert bus.published == []
