# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One look of the onex TUI at the stored sign-in, and what it does next (OMN-27629 AC13)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_onex_setup_effect.models.model_tui_status import (
    ModelTuiStatus,
)

__all__ = ["ModelSetupAccountLook", "ModelSetupAccountSeen", "ModelSetupAccountStep"]


class ModelSetupAccountSeen(BaseModel):
    """What the last look found."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    environment: str
    account: str | None
    #: The status read has named the stored account before. From then on another name in
    #: it is out of date; a status that never did is a caller's own.
    agreed: bool = False
    #: Cloud is to be checked again as soon as no task runs.
    recheck_due: bool = False
    #: How that person was signed in, or why nobody was, in the sign-in node's word.
    kind: str = ""
    #: The last sign-out was made in this window, and nobody has signed in since.
    own_sign_out: bool = False


class ModelSetupAccountLook(BaseModel):
    """The stored sign-in now, beside what the TUI shows."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    environment: str
    account: str | None
    #: None before the first look.
    seen: ModelSetupAccountSeen | None
    #: The environment the TUI shows.
    shown_environment: str
    status: ModelTuiStatus
    status_read: bool
    busy: bool
    #: The second look in a row that may find nobody signed in: a file that is being
    #: saved reads as nobody too, so one look is not enough to say so.
    again: bool = False
    #: The timed look, or one at the end of a task or a status read: each can fall in
    #: the moment another window changes its sign-in.
    glance: bool = False
    #: How the person is signed in, or why nobody is, in the sign-in node's word: "long"
    #: for a long-lived sign-in; "left" when nobody is, and neither a short sign-in that
    #: ended nor a damaged file is why.
    kind: str = ""
    #: The start screen opens if nobody is signed in.
    start_screen_next: bool = False


class ModelSetupAccountStep(BaseModel):
    """What the TUI does after a look."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    seen: ModelSetupAccountSeen | None
    show_account: bool = False
    #: Draw the status line, the open page's tab row and the next step again.
    draw: bool = False
    recheck_cloud: bool = False
    #: The word of a notice that the person is gone, not by this window; "": none.
    notice: str = ""
    #: The word for the start screen that opens now; "": its own.
    gate_notice: str = ""
    #: The environment and account an open Settings page is told; None: nothing new.
    tell_settings: tuple[str, str | None] | None = None
    #: Nobody was found while the TUI names somebody: look once more before the sign-in
    #: screen opens.
    look_again: bool = False
