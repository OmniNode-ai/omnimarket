# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the onex TUI does when a look at the stored sign-in finds another account or
environment: another window signed in or out, or switched (OMN-27629 AC13)."""

from __future__ import annotations

from collections.abc import Callable

from omnimarket.nodes.node_onex_setup_effect.models.model_setup_account_look import (
    ModelSetupAccountLook,
    ModelSetupAccountSeen,
    ModelSetupAccountStep,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_status import (
    ModelTuiStatus,
)

__all__ = ["HandlerSetupAccountWatch", "header_name"]


class HandlerSetupAccountWatch:
    """Compare a look with the last one and with what the TUI shows. It reads nothing."""

    def handle(self, look: ModelSetupAccountLook) -> ModelSetupAccountStep:
        """The next step of the TUI, and what the next look is compared with."""
        last = look.seen
        signed_out = look.status_read and self._signed_out(look)
        look_again = bool(
            look.glance and look.account is None and look.status.signed_in
        )
        agrees = look.status_read and look.account == look.status.account
        # So does a sign-in or a switch seen while the first status read is under way: that
        # read may still name who was signed in before.
        news = last is not None and (look.environment, look.account) != (
            last.environment,
            last.account,
        )
        agreed = (
            agrees
            or (last is not None and last.agreed)
            or (news and not look.status_read)
        )
        # A status read that landed late, or during a task, can leave the TUI on another
        # environment or person than the stored one, with nothing new since the last look.
        moved = last is not None and (
            look.environment != last.environment
            or (agreed and look.environment != look.shown_environment)
        )
        if look_again and not moved:  # as if nobody had looked
            return ModelSetupAccountStep(seen=last, look_again=True)
        if last is not None and moved and look.busy:
            # A task keeps the environment it was sent to: a switch waits for its end. A
            # sign-out from the environment shown does not, nor does its person where a
            # status read has moved the TUI there already.
            there = look.environment == look.shown_environment
            other_there = look.account is not None and there and not agrees
            return ModelSetupAccountStep(
                seen=last,
                show_account=signed_out or other_there or not look.status_read,
                draw=signed_out,
                # An open Settings page goes where the header is, not before it.
                tell_settings=(look.environment, look.account)
                if there and not look_again
                else None,
                look_again=look_again,
            )
        other_person = look.account is not None and (
            (last is not None and look.account != last.account)
            or (agreed and not agrees)
        )
        changed = signed_out or (
            look.status_read and last is not None and (moved or other_person)
        )
        due = changed or (last is not None and last.recheck_due)
        recheck = due and not look.busy  # E14: a sent task finishes first
        return ModelSetupAccountStep(
            seen=ModelSetupAccountSeen(
                environment=look.environment,
                account=look.account,
                agreed=agreed,
                recheck_due=due and not recheck,
            ),
            # Before the first status read too: that read takes seconds.
            show_account=changed or not look.status_read,
            draw=changed or recheck,
            recheck_cloud=recheck,
            tell_settings=(look.environment, look.account),
            look_again=look_again,
        )

    @staticmethod
    def _signed_out(look: ModelSetupAccountLook) -> bool:
        """Still nobody at the second look, while the TUI names somebody."""
        return bool(
            look.again
            and look.account is None
            and look.status.signed_in
            and look.environment == look.shown_environment
        )


def header_name(status: ModelTuiStatus, person: Callable[[], str], cells: int) -> str:
    """The name at the top right, cut to ``cells``: the saved name, else the email before
    its @; the signed-out words, or nothing before the first read."""
    words = tui_design().words
    if status.signed_in is None:
        shown = ""
    elif status.signed_in:
        account = status.account or ""
        shown = person() or account.partition("@")[0] or account
        shown = shown or str(words["header_signed_out"])
    else:
        shown = str(words["header_signed_out"])
    if len(shown) > cells:
        shown = str(words["name_cut"]).format(shown=shown[: cells - 1])
    return shown
