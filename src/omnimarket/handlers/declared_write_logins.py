# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How a login is compared with the declared write logins (OMN-28008, OMN-28574)."""

from __future__ import annotations


def login_key(login: object) -> str:
    """A login as compared: an App's ``app/`` prefix and ``[bot]`` suffix dropped."""
    text = str(login or "").strip().lower().removeprefix("app/")
    return text.removesuffix("[bot]")


__all__: list[str] = ["login_key"]
