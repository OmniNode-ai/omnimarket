# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the disk says about the sign-in of the chosen environment (OMN-27629 AC13, AC15)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

__all__ = ["ModelStoredSignIn"]


class ModelStoredSignIn(BaseModel):
    """Who is signed in, and how. It holds no token."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    account: str | None = None
    name: str | None = None
    #: ``short`` and ``long`` are sign-ins. Without one: ``ended`` when a short one ended
    #: after a break, ``unreadable`` when the files cannot be read, else ``left``. onex
    #: keeps no note when the server refuses a long-lived one, so that is ``left`` too.
    kind: Literal["short", "long", "left", "ended", "unreadable"] = "unreadable"
    #: A short sign-in ended after a break, and nobody has signed in since.
    ended: bool = False
