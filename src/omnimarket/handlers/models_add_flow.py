# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What ``onex models add`` does after its arguments are checked (OMN-26620 Amendment 23).

A Local Model is added and tested by the setup handler; a hosted key is stored by
:func:`~omnimarket.handlers.handler_model_keys.add_key`. Both print the test, and a
failed add says nothing was saved.
"""

from __future__ import annotations

import sys

import click

from omnimarket.handlers import handler_model_keys as model_keys
from omnimarket.handlers.model_key_words import key_was_kept
from omnimarket.handlers.models_test_output import (
    NOT_ROUTED,
    model_test_words,
    nothing_saved_words,
    show_detail,
    show_model_test,
)
from omnimarket.handlers.routing.byok_provider_backends import (
    resolve_byok_provider_backend,
)
from omnimarket.handlers.routing.local_byok_route import server_base
from omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup import (
    LOCAL_URL_PROVIDER,
    HandlerModelSetup,
    ModelSetupRefusedError,
    model_test_bound,
)
from omnimarket.nodes.node_model_setup_effect.models.model_model_setup_request import (
    ModelModelSetupRequest,
)
from omnimarket.nodes.node_model_setup_effect.models.model_model_setup_result import (
    ModelModelStatus,
    ModelModelTestResult,
)


def add_local_model(
    handler: HandlerModelSetup,
    model_options: tuple[str, ...],
    url: str,
    as_json: bool,
    verbose: bool,
) -> None:
    """Declare a Local Model, show each pinned test, and exit 1 unless all passed."""
    if not as_json:  # A23 fixer f14, item 1: say the real bound here too
        click.echo(
            f"Waiting for {model_options[0]} to answer "
            f"(up to {model_test_bound('local', url)} s)..."
        )
    try:
        added = handler.handle(
            ModelModelSetupRequest(operation="add_local", url=url, models=model_options)
        )
    except ModelSetupRefusedError as refusal:
        if verbose:
            show_detail(getattr(refusal, "detail", None), verbose)
        raise click.ClickException(str(refusal)) from None
    # The add ran one pinned test delegation per named model already.
    saved = all(result.status != "failed" for result in added.tests)
    for result in added.tests:
        show_model_test(result, as_json, verbose=verbose, saved=saved)
    if not saved and not as_json:
        click.echo(nothing_saved_words(added.tests))
    if any(result.status != "passed" for result in added.tests):
        sys.exit(1)


def add_hosted_key(
    name: str,
    key: str,
    model_options: tuple[str, ...],
    url: str | None,
    ask_model: model_keys.AskModel,
    as_json: bool,
    verbose: bool,
) -> None:
    """Store ``name``'s key through the shared path, show its test, exit 1 unless passed."""
    # OMN-20816: the shared path; the dashboard's GET /models lists what it stores.
    try:
        result = model_keys.add_key(
            name, key, model_options, url=url, ask_model=ask_model, echo=click.echo
        )
    except model_keys.ModelKeyRefusedError as refusal:
        # OMN-26620 Amendment 23 fixer f10, item 1: one plain line with the command
        # that adds it again, and no "Error:" prefix (as models list words a refusal).
        said = str(refusal)
        if said.endswith("then add it again."):
            said = (
                said.removesuffix("add it again.")
                + f"run onex models add {name} again."
            )
        click.echo(said, err=True)
        sys.exit(1)
    except KeyboardInterrupt:
        # A23 fixer f10, item 3: Ctrl-C, a closed terminal or a timeout part way.
        click.echo(
            "onex models add stopped before the test finished. Nothing was saved.",
            err=True,
        )
        sys.exit(130)
    saved = key_was_kept(result.status)
    show_model_test(result, as_json, verbose=verbose, saved=saved)
    if not saved and not as_json:
        click.echo(nothing_saved_words([result]))
    if result.status != "passed":
        sys.exit(1)


def shown_test(row: ModelModelStatus) -> ModelModelTestResult | None:
    """The last test ``onex models list`` shows for ``row``, or None.

    A Local Model's test is stored under its backend id, which a model that
    replaces it takes over, so a test counts only for a model still set up on the
    server it names (OMN-26620 AC182). Without the provider's own test, a model's
    failure is shown before another's pass. A key's stays as routing reads it.
    """
    if row.provider != LOCAL_URL_PROVIDER:
        return row.last_test

    def counts(test: ModelModelTestResult | None) -> bool:
        return test is not None and any(
            test.model == m.model
            and (
                test.endpoint is None
                or server_base(test.endpoint) == server_base(m.base_url)
            )
            for m in row.local_models
        )

    if counts(row.last_test):
        return row.last_test
    tests = [m.last_test for m in row.local_models if counts(m.last_test)]
    failed = (test for test in tests if test and test.status == "failed")
    return next(failed, tests[0] if tests else None)


def say_last_test(
    row: ModelModelStatus, label: str, models: str, verbose: bool
) -> None:
    """The ``onex models list`` lines for a provider that is set up."""
    last = shown_test(row)
    if last is None:
        click.echo(f"{label} set up, not tested yet{models}")
        if row.provider == LOCAL_URL_PROVIDER:
            click.echo(f"  Run: onex models test {row.provider}")
        return
    if last.status == "passed":
        click.echo(
            f"{label} set up, last test passed {last.tested_at} ({last.model}){models}"
        )
        return
    failed_on = f" on {last.model}" if last.model else ""
    click.echo(
        f"{label} set up, last test FAILED {last.tested_at}{failed_on}: "
        f"{model_test_words(last)}{models}"
    )
    show_detail(last.reason, verbose)
    # A keyed provider; a keyless Local Model has none.
    keyed = resolve_byok_provider_backend(row.provider) is not None
    routed = f"{NOT_ROUTED} " if keyed else ""
    click.echo(f"  {routed}Run: onex models test {row.provider}")
