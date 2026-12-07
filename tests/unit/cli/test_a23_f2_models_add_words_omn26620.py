# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23 fixer f2, item 4: a failed `onex models add` says why, in plain words.

Reviewer g3: after "Nothing was saved" the line said "Run onex models test --verbose to see
why" (nothing was saved, so there is nothing to test) and --verbose printed delegation's own
names (returned_to_caller, every_rung_failed, provider_key_rejected, tenant).

Failure modes: the useless --verbose hint (F1); an internal name on the screen (F2); a refused
key not named as a key problem (F3); a saved key's failed test loses its --verbose hint (F4).
"""

from __future__ import annotations

import click
import pytest
from click.testing import CliRunner

from omnimarket.handlers.models_test_output import (
    nothing_saved_words,
    show_model_test,
)
from omnimarket.nodes.node_model_setup_effect.models.model_model_setup_result import (
    ModelModelTestResult,
)

pytestmark = pytest.mark.unit

INTERNAL = (
    "returned_to_caller",
    "every_rung_failed",
    "pinned_backend_failed",
    "byok-openai-compatible",
    "provider_key_rejected",
    "tenant",
    "--verbose",
)
REASONS = {
    "key": "provider_key_rejected: returned_to_caller every_rung_failed pinned_backend_failed "
    "byok-openai-compatible tenant 5f2",
    "other": "every_rung_failed: pinned_backend_failed on byok-openai-compatible for tenant 5f2",
}


def _failed(reason: str) -> ModelModelTestResult:
    return ModelModelTestResult(
        provider="openai",
        status="failed",
        tested_at="2026-12-06T00:00:00+00:00",
        model="gpt-x",
        reason=reason,
    )


def _shown(result: ModelModelTestResult, *, verbose: bool, saved: bool) -> str:
    @click.command()
    def run() -> None:
        show_model_test(result, False, verbose=verbose, saved=saved)
        if not saved:
            click.echo(nothing_saved_words([result]))

    return CliRunner().invoke(run).output


@pytest.mark.parametrize("kind", sorted(REASONS))
@pytest.mark.parametrize("verbose", [False, True])
def test_a_failed_add_names_the_cause_without_internal_words(
    kind: str, verbose: bool
) -> None:
    said = _shown(_failed(REASONS[kind]), verbose=verbose, saved=False)
    for word in INTERNAL:
        assert word not in said, (word, said)
    assert "Nothing was saved." in said
    assert "run onex models add openai again" in said
    if verbose:
        assert "~/.onex_state" in said  # the log path, in place of the internal reason


def test_a_refused_key_is_said_as_a_key_problem() -> None:
    said = _shown(_failed(REASONS["key"]), verbose=False, saved=False)
    assert "OpenAI refused this key." in said
    assert (
        "Nothing was saved. Check the key and run onex models add openai again." in said
    )


def test_a_saved_key_that_failed_keeps_its_test_hint() -> None:
    said = _shown(_failed(REASONS["other"]), verbose=False, saved=True)
    assert "onex models test" in said
