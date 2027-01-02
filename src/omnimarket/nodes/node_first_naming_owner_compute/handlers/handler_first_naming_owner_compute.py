# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_first_naming_owner_compute."""

from __future__ import annotations

from pydantic import AwareDatetime

from omnimarket.models.model_first_naming import (
    ModelFirstNamingOwnerComputeRequest,
    ModelNaming,
    ModelNamingFacts,
)
from omnimarket.nodes.node_first_naming_owner_compute.models.model_first_naming_owner_compute import (
    ModelFirstNamingOwnerComputeResult,
)


class HandlerFirstNamingOwnerCompute:
    """Handler of the node."""

    def handle(
        self,
        request: ModelFirstNamingOwnerComputeRequest,
    ) -> ModelFirstNamingOwnerComputeResult:
        namings_value = namings(
            facts=request.facts,
        )
        first_owner_value = first_owner(
            namings=namings_value,
        )
        return ModelFirstNamingOwnerComputeResult(
            first_owner=first_owner_value,
        )


def namings(
    facts: tuple[ModelNamingFacts, ...],
) -> tuple[ModelNaming, ...]:
    """For one merged change, give the instant at which each job first named it.

    Each entry of facts is one job. Its claim row names the change when claim_names_it is true, and then
    counts at claimed_at. A hand-off message of the job names the change when handed_at is not None, and
    counts at handed_at. Its closing row names the change when end_names_it is true and ended_at is not
    None, and then counts at ended_at. An instant of a row that does not name the change never counts.
    A job named the change at the earliest of the instants that count. Return one ModelNaming, with the
    version of the job and that instant, for each job that has at least one instant that counts, in the
    order of facts. A job with no counting instant gives no entry.
    """
    result: list[ModelNaming] = []
    for fact in facts:
        instants: list[AwareDatetime] = []
        if fact.claim_names_it:
            instants.append(fact.claimed_at)
        if fact.handed_at is not None:
            instants.append(fact.handed_at)
        if fact.end_names_it and fact.ended_at is not None:
            instants.append(fact.ended_at)
        if instants:
            result.append(ModelNaming(version=fact.version, instant=min(instants)))
    return tuple(result)


def first_owner(
    namings: tuple[ModelNaming, ...],
) -> str | None:
    """Give the version that owns one merged change, or None when nobody owns it.

    The owner is the version that named the change at the earliest instant among all namings. Return
    None when namings is empty. Return None when two different versions both named it at that earliest
    instant, however many later namings there are and whatever follows. Several namings of one version
    at the earliest instant give that version. The result never depends on the order of namings.
    """
    if not namings:
        return None
    earliest = min(naming.instant for naming in namings)
    owners = {naming.version for naming in namings if naming.instant == earliest}
    if len(owners) == 1:
        return next(iter(owners))
    return None
