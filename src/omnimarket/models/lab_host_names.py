# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The fixed list of lab host names a public repository never carries (OMN-28116).

Read by the public boundary check and the pull request write node. The names are
built by join so this module does not spell one.
"""

from __future__ import annotations

from typing import Final

LAB_HOSTS: Final[tuple[str, ...]] = tuple(
    "h" + digits for digits in ("051", "053", "201", "202", "101", "105")
)
