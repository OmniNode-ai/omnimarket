# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19998: a key whose model list is shown or loading is not listed again.

A late second timer for the same provider and key (a slow runner delivers the
provider change after the key is typed) used to call the provider a second
time with the same key.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _found,
    _hosted_listing,
    _open_config,
    _root,
    _Runner,
    _status,
)

pytestmark = pytest.mark.timeout(60)


async def test_a_second_find_for_the_same_key_does_not_list_again() -> None:
    list_models, seen = _hosted_listing()
    app = OnexTui(
        root=_root, runner=_Runner([]), load_status=_status, list_models=list_models
    )
    async with app.run_test(size=(120, 50)) as pilot:
        await _open_config(pilot, app)
        screen = app.screen
        screen.query_one("#provider").value = "anthropic"
        await pilot.pause()
        screen.query_one("#key").value = "test-key-for-listing-0001"
        await pilot.pause(1.5)
        assert len(_found(app).entries) == 2
        # the late event: the same provider and key are scheduled again
        screen._schedule_find()
        await pilot.pause(1.5)
        assert seen == [("anthropic", "test-key-for-listing-0001")]
        assert len(_found(app).entries) == 2
