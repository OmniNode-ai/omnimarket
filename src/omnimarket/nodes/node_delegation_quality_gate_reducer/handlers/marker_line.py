# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Compare a marker line to a declared marker (OMN-19432)."""

from __future__ import annotations

import re

# OMN-19432: characters a model wraps around a marker line it was asked to write
# ("**### ANSWER**", "`### ANSWER`"). Stripped from both the line and the declared
# marker before they are compared; never from the middle of either.
_MARKER_DECORATION = "*_` \t"
_HEADING_PREFIX = re.compile(r"^(#{1,6})[ \t]*(.*)$")


def normalize_marker_line(line: str) -> str:
    """One comparable form of a marker line: case, emphasis, colon and heading level folded.

    ``### Answer``, ``## ANSWER``, ``**### ANSWER**`` and ``### ANSWER:`` all read as
    the declared ``### ANSWER``. Words are never dropped or added, so a line that only
    CONTAINS the marker text ("### ANSWER TO THE QUESTION", "The ANSWER is below")
    stays a different line, and a bare ``ANSWER`` (no heading) stays different from a
    heading marker.
    """
    text = line.strip().strip(_MARKER_DECORATION).rstrip(":").strip(_MARKER_DECORATION)
    heading = _HEADING_PREFIX.match(text)
    if heading is not None:
        text = f"# {heading.group(2)}"
    return " ".join(text.split()).casefold()
