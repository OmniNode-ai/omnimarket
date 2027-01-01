# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28736: when no chosen model answers, a small terminal still shows the whole sentence.

Failure modes this catches: the sentence is cut at the edge of a narrow window, so the
person never reads what to do next, and the provider's text or a rule's name is shown.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui
from tests.unit.nodes.node_onex_setup_effect.test_a23_lane4_task_failure_omn26620 import (
    _failed,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _root,
    _Runner,
    _status,
)

pytestmark = pytest.mark.unit

#: What a run on the person's own computer ends with, as the checker saw it.
_REFUSED = (
    "no model you chose finished the task; do the task in this session (reason: "
    "every_rung_failed; last error: PROVIDER_MODEL_NOT_FOUND (HTTP 404 for model "
    "'vendor/b'): The provider does not offer this model to this key. Models tried: "
    "vendor/a: not offered to this key; vendor/b: not offered to this key.)"
)


def _on_the_screen(app: OnexTui) -> str:
    """The cells that the person sees, row by row, joined where a row was wrapped."""
    rows = app.screen._compositor.render_strips()
    return " ".join(" ".join(strip.text for strip in rows).split())


@pytest.mark.parametrize("size", [(80, 24), (60, 20)], ids=["80x24", "60x20"])
async def test_the_whole_sentence_is_on_a_small_screen(size: tuple[int, int]) -> None:
    runner = _Runner([], code=1, captured=_failed(_REFUSED))
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=size) as pilot:
        for key in "hi":
            await pilot.press(key)
        await pilot.press("enter")
        for _ in range(6):
            await pilot.pause()
        app.clear_notifications()
        await pilot.pause()
        shown = _on_the_screen(app)

    assert "The task did not run:" in shown, shown
    assert "then run the task again." in shown, shown
    for internal in ("every_rung_failed", "PROVIDER_MODEL_NOT_FOUND", "HTTP 404"):
        assert internal not in shown, shown
