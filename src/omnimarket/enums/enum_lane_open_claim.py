# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Closed sets of the one-open-claim decision (OMN-28694); written by node_node_frame_compute."""

from __future__ import annotations

from enum import StrEnum


class EnumLaneRowKind(StrEnum):
    """One closed set of the protocol."""

    CLAIM = "claim"
    CLOSING = "closing"


class EnumLaneAdmission(StrEnum):
    """One closed set of the protocol."""

    ACCEPT = "accept"
    REFUSE = "refuse"
