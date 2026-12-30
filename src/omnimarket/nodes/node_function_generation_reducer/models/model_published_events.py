# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The events the reducer publishes, declared by the node that publishes them (OMN-28637).

The runtime publishes a returned model on the topic ``published_events`` names for its class. Each class
adds nothing to the shared record that its consumers read."""

from __future__ import annotations

from omnimarket.models.function_generation import (
    ModelGenerationCheckDue,
    ModelGenerationEarlierRunDue,
    ModelGenerationPageDue,
    ModelGenerationStateReduced,
)


class GenerationStateReduced(ModelGenerationStateReduced):
    """A run's row changed: what to send, and whether the run is open."""


class GenerationCheckDue(ModelGenerationCheckDue):
    """A tick's time for one open run."""


class GenerationEarlierRunDue(ModelGenerationEarlierRunDue):
    """A continuation requests a snapshot of the named pass."""


class GenerationPageDue(ModelGenerationPageDue):
    """A tick's request for the next page of stored runs."""


__all__ = [
    "GenerationCheckDue",
    "GenerationEarlierRunDue",
    "GenerationPageDue",
    "GenerationStateReduced",
]
