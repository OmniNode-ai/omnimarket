# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed handlers for local calls and server-side reconciliation."""

__all__ = ["HandlerLaneIntakeCreate", "HandlerLocalAccessMode"]


def __getattr__(name: str) -> type:
    """Load public handlers only when requested by a caller."""
    if name == "HandlerLaneIntakeCreate":
        from .handler_lane_intake_create import HandlerLaneIntakeCreate

        return HandlerLaneIntakeCreate
    if name == "HandlerLocalAccessMode":
        from .handler_local_access_mode import HandlerLocalAccessMode

        return HandlerLocalAccessMode
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
