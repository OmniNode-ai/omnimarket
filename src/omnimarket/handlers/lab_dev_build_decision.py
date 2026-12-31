# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab dev build's pinned commits and their label, shared by the decision node and the registry read."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from datetime import UTC, datetime

_COMMIT = re.compile(r"^[0-9a-f]{40}$")
STAMP_FORMAT = "%Y%m%dT%H%M%SZ"
PIN_END_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_PIN_FIELDS = 2


class LabDevBuildError(RuntimeError):
    """A read or a declaration the build cannot go on from; the job fails and says why."""


def parse_extras(text: str, now: datetime) -> tuple[str, ...]:
    """The commits laid over dev while their pin stands: ``<40-hex sha> <UTC end time>`` per line.

    A malformed line is a refusal, never a skip: a pin read wrong would drop the commit it exists to keep.
    """
    kept: list[str] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        fields = line.split()
        if len(fields) != _PIN_FIELDS or not _COMMIT.match(fields[0]):
            msg = f"extras line {number} is not '<40-hex sha> <UTC end time>'"
            raise LabDevBuildError(msg)
        try:
            ends = datetime.strptime(fields[1], PIN_END_FORMAT).replace(tzinfo=UTC)
        except ValueError:
            msg = f"extras line {number} has an end time that is not {PIN_END_FORMAT}"
            raise LabDevBuildError(msg) from None
        if ends > now:
            kept.append(fields[0])
    return tuple(kept)


def extras_fingerprint(extras: Sequence[str]) -> str:
    """A short order-free identity of the pinned commits; ``-`` when there are none."""
    if not extras:
        return "-"
    return hashlib.sha256(",".join(sorted(extras)).encode()).hexdigest()[:16]


__all__: list[str] = [
    "LabDevBuildError",
    "extras_fingerprint",
    "parse_extras",
]
