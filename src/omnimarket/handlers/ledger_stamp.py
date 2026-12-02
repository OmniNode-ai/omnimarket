# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""The ledger row timestamp parser, apart from the work-ledger fold (OMN-24052).

A handler that only needs to read one row timestamp imports this module, not the
fold: the fold pulls the work event union and the state node, which cost the
composed runtime boot about 0.7 s on the event loop at handler wiring.
"""

from __future__ import annotations

from datetime import UTC, datetime


def parse_stamp(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


__all__ = ["parse_stamp"]
