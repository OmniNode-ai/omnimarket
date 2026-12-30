# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Causes of a not_placed landing worker that more than one node names."""

from enum import StrEnum


class EnumWorkerNotPlacedCause(StrEnum):
    """Why a worker could not be run on its target."""

    NO_CLONE = "no-clone"
