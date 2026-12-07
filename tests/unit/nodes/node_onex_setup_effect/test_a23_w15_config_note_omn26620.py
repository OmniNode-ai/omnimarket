# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 5 (AC117), Config screen note: never the provider's own text.

Failure mode: when a key's test ended without a list, the Config/Providers screen's
#note showed ``listing.message``, which for an HTTP refusal is the provider's own
error body (here "Error code: 401 - {'error': ...") and can echo a key fragment.
The note must show the plain words from tui_design.yaml for the outcome instead.
"""

from __future__ import annotations

import pytest

from omnimarket.handlers.routing.byok_model_listing import ModelByokModelListing
from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _open_config,
    _root,
    _Runner,
    _status,
    _wait_for_models,
)

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_FRAGMENT = "sk-FAKEFRAGMENT-9d41"
_RAW = (
    "Error code: 401 - {'error': {'message': 'Incorrect API key provided: "
    + _FRAGMENT
    + "', 'type': 'invalid_request_error'}}"
)

_CASES = [
    ("rejected", None, "refused this key"),
    ("billing", None, "account has no credit"),
    ("inconclusive", None, "did not answer"),
    ("unsupported", None, "no model list"),
    ("refused", "suspended", "account is suspended"),
    ("refused", "moderation", "content check"),
]


@pytest.mark.parametrize(("outcome", "refusal", "words"), _CASES)
async def test_the_config_note_says_plain_words_never_the_provider_text(
    outcome: str, refusal: str | None, words: str
) -> None:
    def list_models(provider: str, key: str) -> ModelByokModelListing:
        return ModelByokModelListing(
            provider=provider, outcome=outcome, message=_RAW, refusal=refusal
        )

    app = OnexTui(
        root=_root, runner=_Runner([]), load_status=_status, list_models=list_models
    )
    async with app.run_test(size=(120, 50)) as pilot:
        await _open_config(pilot, app)
        screen = app.screen
        screen.query_one("#provider").value = "openai"
        await pilot.pause()
        screen.query_one("#key").value = "sk-bad-key-value"
        await _wait_for_models(pilot)
        shown = " ".join(str(screen.query_one("#note").render()).split())
        assert words in shown, shown
        assert "Error code" not in shown
        assert _FRAGMENT not in shown
        assert "401" not in shown
        assert not screen.query_one("#found").display
