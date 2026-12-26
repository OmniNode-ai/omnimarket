# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A pasted text goes along with a task for OmniNode Cloud (OMN-26620 AC207).

Failure mode: only a task for a model of your own takes the text along; the cloud gets the
short mark alone.
"""

from __future__ import annotations

from tests.unit.nodes.node_onex_setup_effect.test_pasted_text_omn26620_a32 import (
    CODE,
    FIVE,
    Passage,
    TaskContext,
    _app,
    _Models,
    _paste,
    _send,
    _type,
    models,
    offline,
    pytestmark,
    settle,
)

__all__ = ["models", "offline", "pytestmark"]


async def test_ac207_a_task_for_the_cloud_takes_the_whole_text_along(
    models: _Models,
) -> None:
    """The task is shown with the mark, and the text goes beside it."""
    the_app = _app(models)
    async with the_app.run_test(size=(100, 30)) as pilot:
        await settle(pilot, 8)
        the_app._cloud = True
        await _type(pilot, "Explain ")
        await _paste(pilot, CODE)
        task, along = await _send(pilot, models)
        assert models.sent[-1][0] == "cloud"
        assert task == f"Explain {FIVE}"
        assert along == TaskContext(texts=(Passage(CODE, FIVE),))
