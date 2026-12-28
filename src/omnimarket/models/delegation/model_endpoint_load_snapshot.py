# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""The lab model servers' queues, read once and evaluated as of one instant (OMN-26534)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from omnimarket.models.delegation.model_endpoint_load import ModelEndpointLoad
from omnimarket.models.delegation.wire import ModelTierModel


class ModelEndpointLoadSnapshot(BaseModel):
    """Every declared lab endpoint's load, taken once per decision.

    Like the provider quota snapshot, it is an INPUT to routing, read at the
    caller's boundary and passed in, so the pick is a pure function of its
    inputs: the same snapshot gives the same pick in a replay. ``as_of`` and
    :meth:`describe` put the readings into the decision's rationale, which is
    the decision's provenance.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    as_of: datetime
    loads: tuple[ModelEndpointLoad, ...] = ()

    def load_of(self, backend_ref: str) -> ModelEndpointLoad | None:
        """The reading for ``backend_ref``, or ``None`` when the snapshot has none."""
        return next(
            (load for load in self.loads if load.backend_ref == backend_ref), None
        )

    def unanswering(self) -> frozenset[str]:
        """The backends whose server gave no HTTP answer to the read."""
        return frozenset(load.backend_ref for load in self.loads if not load.answering)

    def explains(
        self, selected: ModelTierModel, spread_members: frozenset[str]
    ) -> bool:
        """Whether these readings bear on the pick of ``selected``.

        It is a spread member or a fallback standing in for a rung, or it was read
        while another server gave no answer.
        """
        if selected.backend_ref in spread_members:
            return True
        if getattr(selected, "stands_in_for", None) is not None:
            return True
        reading = self.load_of(selected.backend_ref)
        return reading is not None and reading.readable and bool(self.unanswering())

    def describe(self) -> str:
        """One line naming each reading, for the decision's rationale."""
        readings = ", ".join(
            f"{load.backend_ref}={load.waiting}"
            + (
                f" (+{load.running} running, {load.house_places} house places)"
                if load.house_places is not None
                else f" (+{load.running} running)"
                if load.running
                else ""
            )
            if load.waiting is not None
            else f"{load.backend_ref}=unreadable ({load.reason})"
            for load in self.loads
        )
        return f"waiting requests as of {self.as_of.isoformat()}: {readings}"


__all__: list[str] = ["ModelEndpointLoadSnapshot"]
