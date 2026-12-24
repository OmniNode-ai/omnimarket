# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A runtime that supplies no panel overlay folds with the contract's default panel (OMN-27304).

On the dev runtime the reducer raised ``NodeOverlayNotFoundError``: no settings-store record and no overlay file named
a panel. An absent overlay now reads the contract's ``default_panel``; a broken one still refuses.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.models.work_state_projection.model_work_state_projected_event import (
    EnumWorkStateProjectorProfile,
)
from omnimarket.nodes.node_work_state_panel_reducer.handlers.handler_work_state_panel_reducer import (
    HandlerWorkStatePanelReducer,
)
from omnimarket.nodes.node_work_state_panel_reducer.state_codec import decode
from tests.nodes.node_work_state_panel_reducer.harness import (
    StateIoRowStore,
    run_event,
)
from tests.nodes.node_work_state_panel_reducer.support import NOW, event

pytestmark = pytest.mark.unit


def _handler(tmp_path: Path, **extra: str) -> HandlerWorkStatePanelReducer:
    """A handler whose process declares no settings store and whose one overlay root is empty."""
    environ = {"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path), "HOME": str(tmp_path)}
    return HandlerWorkStatePanelReducer(clock=lambda: NOW, environ=environ | extra)


def test_overlay_absent_folds_with_the_contract_default(tmp_path: Path) -> None:
    store = StateIoRowStore()
    result = run_event(store, _handler(tmp_path), event(100))
    assert len(result["projections"]) == 1
    assert decode(store.rows["file_sources"][0]).epoch == 1


def test_overlay_absent_writes_nothing_for_another_projector(tmp_path: Path) -> None:
    store = StateIoRowStore()
    other = event(100, projector=EnumWorkStateProjectorProfile.UNREAD)
    assert run_event(store, _handler(tmp_path), other) == {"projections": []}
    assert store.rows == {}


@pytest.mark.parametrize("content", [None, "panels: []\n"])
def test_overlay_pinned_but_broken_still_refuses(
    tmp_path: Path, content: str | None
) -> None:
    path = tmp_path / "pinned.yaml"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    handler = _handler(tmp_path, ONEX_WORK_STATE_PANEL_OVERLAY=str(path))
    store = StateIoRowStore()
    with pytest.raises(NodeOverlayError):
        run_event(store, handler, event(100))
    assert store.rows == {}
