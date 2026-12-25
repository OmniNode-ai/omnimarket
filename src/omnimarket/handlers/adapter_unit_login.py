# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one place a unit's database login is read from the process the host store reader started (OMN-24239).

A registry unit that declares ``store_environment`` starts its program through the host store reader, which reads each
named store key and hands the value to the program in a process variable; no file holds it. The login is a secret the
store keeps, not a node setting, so node packages call this function with the variable name their settings overlay
names and never read the process environment themselves. An unset variable answers an empty string: the caller refuses
by name, and no message carries the value.
"""

from __future__ import annotations

import os

__all__ = ["unit_login"]


def unit_login(name: str) -> str:
    """The login the host store reader handed this process in ``name``, or an empty string."""
    return os.environ.get(name, "").strip()
