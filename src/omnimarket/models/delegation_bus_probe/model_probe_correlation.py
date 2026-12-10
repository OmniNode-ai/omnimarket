# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A bus probe's correlation id carries its own issue time, so the judge needs no state.

The high 64 bits are a fixed marker, the low 64 bits are the issue time in epoch seconds. A delegation terminal whose
correlation id lacks the marker is not a bus probe and the judge ignores it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

PROBE_ID_MARKER = 0x0DE1_E6A7_B05F_0B0E


def encode_probe_correlation_id(issued_at: datetime) -> UUID:
    """The probe's correlation id for the second it is issued."""
    seconds = int(issued_at.astimezone(UTC).timestamp())
    if seconds < 0:
        raise ValueError("issued_at must not precede the epoch")
    return UUID(int=(PROBE_ID_MARKER << 64) | seconds)


def decode_probe_issued_at(correlation_id: UUID) -> datetime | None:
    """The issue time a bus probe id carries, or None for any other id."""
    if correlation_id.int >> 64 != PROBE_ID_MARKER:
        return None
    return datetime.fromtimestamp(correlation_id.int & ((1 << 64) - 1), tz=UTC)


__all__: list[str] = [
    "PROBE_ID_MARKER",
    "decode_probe_issued_at",
    "encode_probe_correlation_id",
]
