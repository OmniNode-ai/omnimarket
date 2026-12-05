# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What ``onex models test`` and ``onex models add`` print for one key test."""

from __future__ import annotations

import click

from omnimarket.handlers import handler_model_keys as model_keys
from omnimarket.handlers import model_provider_labels as provider_labels
from omnimarket.handlers.model_failure_words import plain_failure
from omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup import (
    LOCAL_URL_PROVIDER,
)
from omnimarket.nodes.node_model_setup_effect.models.model_model_setup_result import (
    ModelModelTestResult,
)

NOT_ROUTED = "Delegation does not use this key until its test passes."


def model_test_words(
    result: ModelModelTestResult, *, headline: bool = False, then: str = ""
) -> str:
    """A failed or throttled test's reason in plain words (OMN-26620 AC51)."""
    return plain_failure(
        result.reason,
        label=provider_labels.MODEL_LABELS[result.provider],
        local=result.provider == LOCAL_URL_PROVIDER,
        endpoint=result.endpoint,
        headline=headline,
        then=then,
    )


def show_detail(reason: str | None, verbose: bool) -> None:
    if verbose and reason:
        click.echo(f"  Detail: {reason}")


def show_model_test(
    result: ModelModelTestResult,
    as_json: bool,
    *,
    verbose: bool = False,
    saved: bool = True,
) -> None:
    """Print one test. ``saved`` is False for a failed add, which keeps nothing."""
    if as_json:
        click.echo(result.model_dump_json())
        return
    label = f"{provider_labels.MODEL_LABELS[result.provider]:<{provider_labels.LABEL_WIDTH}}"
    if result.status == "passed":
        # The model's name, never the route's id (OMN-26620 AC51).
        answered = f" ({result.model})" if result.model else ""
        click.echo(f"{label} ✓ answered{answered}")
    elif result.status == "throttled":
        # OMN-21464: the provider answered 429. The key was not judged.
        throttled_on = f"{result.model}: " if result.model else ""
        click.echo(f"{label} ~ {throttled_on}{model_test_words(result)}")
        click.echo(
            "  The provider is throttling this model; that is not a verdict on "
            "your key. Delegation still uses it."
        )
        click.echo(f"  Try again shortly: onex models test {result.provider}")
        show_detail(result.reason, verbose)
    elif result.status == "failed":
        failed_on = f"{result.model}: " if result.model else ""
        # A rolled-back add has nothing to test again (AC52).
        then = "run onex models test" if saved else ""
        words = model_test_words(result, headline=True, then=then)
        click.echo(f"{label} ✗ {failed_on}{words}")
        if saved:
            if result.provider != LOCAL_URL_PROVIDER:
                # OMN-21259: a key that failed its test is kept but not routed.
                click.echo(f"  {NOT_ROUTED}")
            click.echo(f"  Fix it, then run: onex models test {result.provider}")
        show_detail(result.reason, verbose)
    elif result.provider == LOCAL_URL_PROVIDER:
        click.echo(f"{label} not set up. {model_keys.LOCAL_HOW}")
    else:
        click.echo(
            f"{label} not set up. Add it with: onex models add {result.provider}"
        )


__all__: list[str] = [
    "NOT_ROUTED",
    "model_test_words",
    "show_detail",
    "show_model_test",
]
