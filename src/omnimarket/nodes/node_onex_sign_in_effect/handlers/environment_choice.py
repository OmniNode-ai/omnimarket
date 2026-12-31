# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which environment this onex run uses (OMN-27629 AC12).

Plain ``onex`` uses the environments file's default (prod). ``onex --staging`` and
``onex --dev`` pick staging or dev for that one run: the launcher takes the flag off
the command line and puts the name in ``ONEX_ENV``, so every onex the run starts
(the onex TUI runs the onex CLI for its work) uses the same environment. The flags
are for the OmniNode team and are not listed in ``onex --help``.

Order: the flag (``ONEX_ENV``), then ``onex settings --environment``, then the
file's default.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from omnimarket.handlers.adapter_run_environment import (
    RUN_ENVIRONMENT_ENV,
    run_environment,
)

__all__ = [
    "ENVIRONMENT_FLAGS",
    "FLAG_OFF_PROD",
    "RUN_ENVIRONMENT_ENV",
    "badge_for",
    "chosen_environment_name",
    "take_environment_flags",
]

#: The flags bare ``onex`` takes before its command, and the environment each picks.
ENVIRONMENT_FLAGS: Final[dict[str, str]] = {
    "--dev": "dev",
    "--staging": "staging",
    "--prod": "prod",
}

#: What a printed command needs to stay in its environment. Prod needs nothing, and onex
#: has no flag for an environment that a person's own file names.
FLAG_OFF_PROD: Final[dict[str, str]] = {"dev": " --dev", "staging": " --staging"}

#: The environment that shows no badge: what customers use.
_NO_BADGE: Final[str] = "prod"


class EnvironmentFlagError(ValueError):
    """Two different environment flags on one command line."""


def take_environment_flags(args: Sequence[str]) -> tuple[list[str], str | None]:
    """Split the leading environment flags off ``args``.

    Only flags before the first other word count, so ``onex delegate "--dev"``
    keeps its prompt. Two different flags are refused rather than one winning.
    """
    rest = list(args)
    chosen: str | None = None
    while rest and rest[0] in ENVIRONMENT_FLAGS:
        name = ENVIRONMENT_FLAGS[rest.pop(0)]
        if chosen is not None and chosen != name:
            raise EnvironmentFlagError(
                f"pick one environment: --{chosen} and --{name} were both given."
            )
        chosen = name
    return rest, chosen


def chosen_environment_name(saved: str | None, default: str) -> str:
    """The environment this run uses: the flag, then the saved choice, then the default."""
    return run_environment() or saved or default


def badge_for(environment: str) -> str:
    """``DEV`` or ``STAGING`` off prod; nothing on prod."""
    return "" if environment == _NO_BADGE else environment.upper()


def sign_in_command(environment: str) -> str:
    """``onex login`` for ``environment``: plain on prod, with its flag off prod, so
    a line read on dev never sends the reader to prod's sign-in (OMN-27629)."""
    return f"onex{FLAG_OFF_PROD.get(environment, '')} login"
