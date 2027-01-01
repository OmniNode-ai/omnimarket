# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the onex TUI does when a look at the stored sign-in finds another account or
environment: another window signed in or out, or switched (OMN-27629 AC13)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Final

from omnimarket.nodes.node_onex_setup_effect.models.model_setup_account_look import (
    ModelSetupAccountLook,
    ModelSetupAccountSeen,
    ModelSetupAccountStep,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_status import (
    ModelTuiStatus,
)

__all__ = [
    "UNREADABLE",
    "HandlerSetupAccountWatch",
    "header_name",
    "signs_here",
    "who_and_how",
]

#: What ``who_and_how`` stands for when the sign-in node cannot be asked.
UNREADABLE: Final[tuple[str | None, str]] = (None, "unreadable")


class HandlerSetupAccountWatch:
    """Compare a look with the last one and with what the TUI shows. It reads nothing."""

    def handle(self, look: ModelSetupAccountLook) -> ModelSetupAccountStep:
        """The next step of the TUI, and what the next look is compared with."""
        last = look.seen
        signed_out = look.status_read and self._signed_out(look)
        notice, gate_notice = self._left_elsewhere(look)
        # /logout here takes effect after its command began: until a look finds nobody,
        # the person found is still the old one. After that it is a new sign-in.
        own_sign_out = bool(
            last is not None
            and last.own_sign_out
            and (look.account is None or (look.busy and last.account is not None))
        )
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
            # The person of the environment it was sent to is followed all the same.
            seen = last
            if look.environment == last.environment and not look_again:
                seen = last.model_copy(
                    update={
                        "account": look.account,
                        "kind": look.kind,
                        "own_sign_out": own_sign_out,
                    }
                )
            return ModelSetupAccountStep(
                seen=seen,
                show_account=signed_out or other_there or not look.status_read,
                draw=signed_out,
                notice=notice,
                gate_notice=gate_notice,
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
                kind=look.kind,
                own_sign_out=own_sign_out,
            ),
            # Before the first status read too: that read takes seconds.
            show_account=changed or not look.status_read,
            draw=changed or recheck,
            recheck_cloud=recheck,
            notice=notice,
            gate_notice=gate_notice,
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

    @staticmethod
    def _left_elsewhere(look: ModelSetupAccountLook) -> tuple[str, str]:
        """The words for a notice and for the start screen when the person is gone, and
        not by this window: one look says it for each time. Nobody can tell why a
        long-lived sign-in went, and then the start screen keeps its own line."""
        last = look.seen
        if last is None or last.environment != look.environment:
            return "", ""
        if last.own_sign_out or look.kind != "left":
            return "", ""
        # A status read may see the sign-out before any look does.
        seen_first = look.status_read and look.status.signed_in is False
        if last.account is None or not (look.again or seen_first):
            return "", ""
        if last.kind == "long":
            return "" if look.start_screen_next else "signed_in_no_more", ""
        if look.start_screen_next:
            return "", "gate_other_window"
        return "gate_other_window", ""


def who_and_how(sign_in: Any) -> tuple[str | None, str]:
    """Who is signed in, and how, or why nobody is, from one read by the sign-in node:
    between two reads a sign-in could go, and look like a sign-out made elsewhere."""
    stored = sign_in.stored_sign_in()
    return stored.account, stored.kind


def signs_here(
    seen: ModelSetupAccountSeen | None, command: str
) -> ModelSetupAccountSeen | None:
    """The last look, with whether this window signs out now. It is asked before the
    command runs: a look can see the sign-out before the command ends."""
    own = {"own_sign_out": command == "logout"}
    return seen.model_copy(update=own) if seen else None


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
