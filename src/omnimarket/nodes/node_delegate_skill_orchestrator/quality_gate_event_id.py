# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The event identifier a quality-gate record is published under.

The emit request embeds the identifier in a spool file name, so it may hold only
``A-Z a-z 0-9 . _ -``. A record key is ``<correlation id>:<attempt index>``; its
colon is not allowed. The encoding is stable (same key, same identifier) and
injective (distinct keys never share one): ``_`` becomes ``__`` and any other
character outside the allowed set becomes ``_`` plus its two-digit hex code.
"""

from __future__ import annotations

import re

EVENT_ID_PREFIX = "delegate-skill-gate-record-"

_UNSAFE = re.compile(r"[^A-Za-z0-9.\-]")


def _escape(match: re.Match[str]) -> str:
    char = match.group(0)
    return "__" if char == "_" else "".join(f"_{b:02x}" for b in char.encode())


def quality_gate_event_id(record_key: str) -> str:
    """The emit-request-safe, replay-stable event identifier for ``record_key``."""
    return EVENT_ID_PREFIX + _UNSAFE.sub(_escape, record_key)


__all__ = ["EVENT_ID_PREFIX", "quality_gate_event_id"]
