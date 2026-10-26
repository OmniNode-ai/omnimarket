# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
from __future__ import annotations

from typing import Any


def refusal(reading: Any) -> str | None:
    """Why the shared rule refuses this host, else None. Judged with no reserved share (OMN-20864): the suites and builds
    placed here are the load the load bar measures."""
    return reading.without_reserve().lane_admission_refusal
