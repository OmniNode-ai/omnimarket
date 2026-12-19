# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Scrubbed ledger rows of a lane whose two starts ended on a host-state exit 75 and which never wrote a CLAIM."""

from __future__ import annotations

LANE = "q-bkmkb-1055c"

ROWS = [
    {
        "row_type": "STATUS",
        "row_lane": LANE,
        "raw_row": "2026-12-18T11:14:20Z | STATUS | lane=q-bkmkb-1055c | exit=75 | status=watcher-state-unavailable | PR watcher state older than its limit on the placed host",
    },
    {
        "row_type": "STATUS",
        "row_lane": LANE,
        "raw_row": "2026-12-18T11:44:31Z | STATUS | lane=q-bkmkb-1055c | exit=75 | status=watcher-state-unavailable | PR watcher state older than its limit on the placed host",
    },
]
