# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The account part of the Settings page of the onex TUI (OMN-27629)."""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict

__all__ = [
    "ModelSetupSettingsPage",
    "ModelSetupSettingsRead",
    "ModelSetupSettingsSeen",
    "SignInShown",
]


#: An environment, and the account signed in there; None for nobody.
SignInShown = tuple[str, str | None]


class ModelSetupSettingsSeen(BaseModel):
    """The environment and account the page shows, and the last ones it was read again
    for; None for none yet."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    drawn: SignInShown | None = None
    followed: SignInShown | None = None
    #: The page shows an environment that was switched to on this very page.
    switched_here: bool = False


class ModelSetupSettingsRead(BaseModel):
    """What `onex settings` read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    view: Mapping[str, object]
    #: What a switch said on the way.
    said: tuple[str, ...] = ()
    #: onex was started with --dev or --staging, which rules the whole run.
    team_run: bool
    #: The read was a switch made on this very page.
    switched_here: bool = False


class ModelSetupSettingsPage(BaseModel):
    """What the page shows of it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: None while nobody is signed in.
    account: str | None
    environment: str
    #: The environment as the page names it.
    environment_shown: str
    environment_listed: bool
    #: The environments a button switches to.
    others: tuple[str, ...]
    #: Above the panels: what a switch did to the sign-in.
    notes: tuple[str, ...]
    switched_here: bool = False
