# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the Settings page of the onex TUI shows of the account, and when it is read
again (OMN-27629)."""

from __future__ import annotations

import logging
import re
from typing import Final

from omnimarket.nodes.node_onex_setup_effect.models.model_setup_settings_page import (
    ModelSetupSettingsPage,
    ModelSetupSettingsRead,
    ModelSetupSettingsSeen,
    SignInShown,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design

__all__ = ["HandlerSetupSettingsPage", "drew", "followed", "waits_for_task"]

#: The log of the onex TUI, which these lines belong to.
_LOG = logging.getLogger("omnimarket.nodes.node_onex_setup_effect.cli_tui")

# What a switch says: the first is shown as written, the second ends in the server's raw
# reason and gets plain words instead.
_SIGNED_OUT_LINE: Final = re.compile(
    r"Signed out of [\w. -]+?"
    r" (\([^\s()]+@[^\s()]+\) first|on this machine; it is not available)\."
)
_UNCONFIRMED_LINE: Final = "The server-side sign-out could not be confirmed:"


#: What a page that could not be read shows: no environment and nobody.
_UNREAD: Final = ("", None)


class HandlerSetupSettingsPage:
    """Turn what `onex settings` read into what the page shows."""

    def handle(self, read: ModelSetupSettingsRead) -> ModelSetupSettingsPage:
        """The account, the environment, and the environments to switch to."""
        view = read.view
        account = view.get("account")
        current = str(view.get("environment") or "")
        label = view.get("environment_label")
        names = view.get("environments")
        listed = names if isinstance(names, list) else []
        # OMN-27629: customers on prod see no switch; the team picks with
        # onex --dev / --staging, which rules the whole run, so no switch then
        # either. Someone left on another environment gets the way back.
        fixed = read.team_run or current == "prod"
        return ModelSetupSettingsPage(
            account=str(account) if account else None,
            environment=current,
            environment_shown=f"{current} ({label})" if label else current,
            environment_listed=len(listed) > 1,
            others=()
            if fixed
            else tuple(str(name) for name in listed if name != current),
            notes=tuple(note for line in read.said if (note := self._note(line))),
            switched_here=read.switched_here,
        )

    @staticmethod
    def _note(line: str) -> str:
        """What the page says of one line of a switch; "" when it says nothing."""
        if line.isprintable() and _SIGNED_OUT_LINE.fullmatch(line):
            return line
        if line.startswith(_UNCONFIRMED_LINE):
            _LOG.debug("settings: %s", line)
            return str(tui_design().words["settings_sign_out_unconfirmed"])
        return ""


def followed(
    seen: ModelSetupSettingsSeen, now: SignInShown
) -> tuple[ModelSetupSettingsSeen, bool]:
    """Whether the page is read again when the environment and account are ``now``, and
    what is kept for the next time. Once for each change, so a read that fails is not
    repeated (AC13)."""
    if seen.drawn is None:
        return seen, False
    if now == seen.drawn:
        return seen.model_copy(update={"followed": None}), False
    if now == seen.followed:
        return seen, False
    return seen.model_copy(update={"followed": now}), True


def drew(
    seen: ModelSetupSettingsSeen, page: ModelSetupSettingsPage | None
) -> ModelSetupSettingsSeen:
    """What is kept once ``page`` is shown; None for one that could not be read. A blank
    page that showed something before is read again at whatever comes next."""
    if page is None:
        shown = _UNREAD if seen.drawn else None
        return seen.model_copy(update={"drawn": shown, "switched_here": False})
    return seen.model_copy(
        update={
            "drawn": (page.environment, page.account),
            "switched_here": page.switched_here,
        }
    )


def waits_for_task(seen: ModelSetupSettingsSeen, kept: str | None) -> bool:
    """Whether the page says that the window follows another one later: a running task
    has ``kept`` the header on the environment it was sent to, while the page shows the
    one chosen now, which its buttons change (AC13). Only an environment waits for a
    task: another person in the same one is followed at the next look. Not for a blank
    page, nor for a switch made on it."""
    if kept is None or seen.switched_here or seen.drawn in (None, _UNREAD):
        return False
    return seen.drawn[0] != kept
