# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Why a delegated prompt is handed back to Claude Code, as a typed value."""

from __future__ import annotations

from enum import StrEnum, unique


@unique
class EnumDelegationHandbackReason(StrEnum):
    """The closed list of reasons a lab model hands a prompt back.

    The value is the machine reason on the terminal; ``user_text`` is what the
    user reads, and it is read from the member, never spelled at a call site.
    """

    NEEDS_FILES = "needs_files"
    NEEDS_TOOL = "needs_tool"
    NEEDS_WEB = "needs_web"

    @property
    def user_text(self) -> str:
        """The hand-back reason as shown to the user."""
        return _USER_TEXT[self]


_USER_TEXT: dict[EnumDelegationHandbackReason, str] = {
    EnumDelegationHandbackReason.NEEDS_FILES: (
        "handed back to Claude Code: this prompt needs files"
    ),
    EnumDelegationHandbackReason.NEEDS_TOOL: (
        "handed back to Claude Code: this prompt needs a tool"
    ),
    EnumDelegationHandbackReason.NEEDS_WEB: (
        "handed back to Claude Code: this prompt needs the web"
    ),
}

__all__ = ["EnumDelegationHandbackReason"]
