# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The outside of the prior-delivery look (OMN-28678): what the effect asks its container for.

No port writes the queue or the ledger, and none takes a lock or a lease. Every read gets the seconds left of
the step's time bound and must end inside them. The queue and the store raise PriorDeliveryPortError when a call
fails; the contract port answers None (no readable head) or a FAILED contract instead.
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from omnimarket.models.model_prior_delivery_look import (
    ModelPriorDeliveryBase,
    ModelPriorDeliveryCompletedKey,
    ModelPriorDeliveryContract,
    ModelPriorDeliveryPlace,
)
from omnimarket.models.model_prior_delivery_look_step import (
    ModelPriorDeliveryLine,
    ModelPriorDeliveryPass,
    ModelPriorDeliveryRecord,
)


class PriorDeliveryPortError(Exception):
    """A read or a store call that failed; raised as PriorDeliveryPortError(operation, reason)."""


class ProtocolPriorDeliverySettings(Protocol):
    def time_bound_seconds(self) -> int | None:
        """The declared setting of the step's time bound; None when unset."""
        ...


class ProtocolPriorDeliveryQueue(Protocol):
    def waiting_code_lines(
        self, observed_at: datetime, seconds_left: float
    ) -> tuple[ModelPriorDeliveryLine, ...]:
        """The waiting code lines in the queue's order, read in bulk from one snapshot, judged at observed_at."""
        ...


class ProtocolPriorDeliveryContracts(Protocol):
    def pin(self, base: ModelPriorDeliveryBase, seconds_left: float) -> str | None:
        """The head commit of the repository's base; None when there is no readable head."""
        ...

    def read(
        self,
        ticket: str,
        commit: str,
        base: ModelPriorDeliveryBase,
        seconds_left: float,
    ) -> ModelPriorDeliveryContract:
        """contracts/<ticket>.yaml at the commit: its text, absent at the commit, or failed."""
        ...


class ProtocolPriorDeliveryStore(Protocol):
    def completed_keys(self) -> tuple[ModelPriorDeliveryCompletedKey, ...]: ...

    def place(self) -> ModelPriorDeliveryPlace | None: ...

    def set_place(self, place: ModelPriorDeliveryPlace) -> None: ...

    def put(self, record: ModelPriorDeliveryRecord) -> bool:
        """Store one record; False when a completed record of its key is already there."""
        ...

    def put_pass(self, record: ModelPriorDeliveryPass) -> None: ...
