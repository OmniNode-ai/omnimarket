# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``--secret-environment`` of the tenant-key secret commands (OMN-26566).

The option names the central store environment a tenant key is written to or
deleted from, so a stability key lands where stability reads and not in the
machine overlay's own environment. Only the central store has environments.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import click


def secret_environment_option(verb: str) -> Callable[[Any], Any]:
    """The click option, its help saying the key is ``verb`` in that environment."""
    return click.option(
        "--secret-environment",
        "secret_environment",
        default=None,
        help=(
            f"The central store environment the key is {verb} (for example "
            "stability, where the stability lane reads). Omit it and the machine "
            "overlay's environment is used. Needs --store central."
        ),
    )


def check_secret_environment(
    secret_environment: str | None, store_choice: str, done: str
) -> None:
    """``--secret-environment`` names a central store environment; refuse it otherwise."""
    if secret_environment is None:
        return
    if not secret_environment.strip():
        raise click.ClickException(
            f"--secret-environment must not be empty; nothing was {done}."
        )
    if store_choice != "central":
        raise click.ClickException(
            f"--secret-environment needs --store central; nothing was {done}."
        )


__all__: list[str] = ["check_secret_environment", "secret_environment_option"]
