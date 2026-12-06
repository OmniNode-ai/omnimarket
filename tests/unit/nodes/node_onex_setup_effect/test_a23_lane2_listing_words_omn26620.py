# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 5 (AC117), onex TUI half: a key that was not tested says why.

Failure mode: a provider that accepted the key but has no credit (billing), an
account the provider refused (moderation, subscription, suspended), a provider
with no model list, and a provider that did not answer all told the customer
"Try the test again when the provider is reachable". Retrying changes nothing for
the first three, and the customer is never told what to do. Each outcome now has
its own plain sentence from tui_design.yaml, in the key window and on the models
screen, and none of them quotes the provider.

Documented codes the outcomes come from (read 2026-12-06): Anthropic
https://platform.claude.com/docs/en/api/errors, Reflection
https://docs.reflection.ai (errors.md), OpenCode https://opencode.ai/docs/go.
"""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from omnimarket.handlers.routing.byok_model_listing import ModelByokModelListing
from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiSelection
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    command,
    model_entry,
    offline,
    settle,
    start,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_PROVIDER_TEXT = "private upstream error 7f3a"
_OLD_WORDS = "Try the test again when the provider is reachable"

_CASES = [
    # outcome, refusal, words that must be on screen
    (
        "billing",
        None,
        [
            "accepted the key, but the account has no credit",
            "Add credit with Anthropic",
        ],
    ),
    ("inconclusive", None, ["did not answer", "Check your internet connection"]),
    ("unsupported", None, ["no model list"]),
    ("refused", "subscription", ["no subscription"]),
    ("refused", "suspended", ["account is suspended"]),
    ("refused", "moderation", ["content check"]),
    ("refused", "refused", ["refused the account"]),
    ("rejected", None, ["refused this key"]),
]


def _listing(outcome: str, refusal: str | None):
    def list_models(provider: str, key: str) -> ModelByokModelListing:
        return ModelByokModelListing(
            provider=provider, outcome=outcome, message=_PROVIDER_TEXT, refusal=refusal
        )

    return list_models


def _app(outcome: str, refusal: str | None):
    backend = Backend()
    made = app(
        backend,
        chosen=lambda: ModelTuiSelection(entries=(model_entry("qwen/qwen3.8-27b"),)),
    )
    made._stored_key = lambda _: SecretStr("sk-or-v1-" + "x" * 20 + "da63")
    made._list_models = _listing(outcome, refusal)
    return made, backend


async def _enter(pilot, made, provider):
    await start(pilot)
    await command(pilot, "config")
    table = made.screen.query_one("#providers")
    table.move_cursor(
        row=next(i for i, k in enumerate(table.rows) if k.value == provider)
    )
    table.focus()
    await pilot.press("enter")
    await settle(pilot)


@pytest.mark.parametrize(("outcome", "refusal", "words"), _CASES)
async def test_the_key_window_says_why_the_key_was_not_tested(outcome, refusal, words):
    made, _ = _app(outcome, refusal)
    async with made.run_test(size=(120, 34)) as pilot:
        await _enter(pilot, made, "anthropic")
        made.screen.query_one("#ks-field").value = "sample-" + "x" * 30
        await pilot.press("enter")
        await settle(pilot)
        shown = " ".join(str(made.screen.query_one("#ks-check").render()).split())
        for word in words:
            assert word in shown, (outcome, refusal, word, shown)
        assert "Nothing was saved." in shown
        assert _OLD_WORDS not in shown
        assert _PROVIDER_TEXT not in shown


async def test_a_listing_that_raised_says_the_provider_did_not_answer():
    made, _ = _app("listed", None)

    def boom(provider: str, key: str):
        raise OSError("socket closed")

    made._list_models = boom
    async with made.run_test(size=(120, 34)) as pilot:
        await _enter(pilot, made, "anthropic")
        made.screen.query_one("#ks-field").value = "sample-" + "x" * 30
        await pilot.press("enter")
        await settle(pilot)
        shown = " ".join(str(made.screen.query_one("#ks-check").render()).split())
        assert "Anthropic did not answer" in shown
        assert _OLD_WORDS not in shown
        assert "socket closed" not in shown


@pytest.mark.parametrize(
    ("outcome", "word"),
    [
        ("billing", "account has no credit"),
        ("inconclusive", "did not answer"),
        ("unsupported", "no model list"),
    ],
)
async def test_the_models_screen_says_why_no_list_was_shown(outcome, word):
    from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _wait_for_models

    made, _ = _app(outcome, None)
    async with made.run_test(size=(120, 34)) as pilot:
        await _enter(pilot, made, "openrouter")  # a provider with a saved key
        await _wait_for_models(pilot)
        shown = " ".join(str(made.screen.query_one("#note").render()).split())
        assert word in shown, shown
        assert _OLD_WORDS not in shown
        assert _PROVIDER_TEXT not in shown
