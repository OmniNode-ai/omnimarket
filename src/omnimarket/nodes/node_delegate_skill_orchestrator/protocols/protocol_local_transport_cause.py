# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Says what a failed provider call means for a local run."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.enums.enum_chosen_model_failure import EnumChosenModelFailure
from omnimarket.enums.enum_delegation_failure_class import (
    EnumDelegationFailureClass,
)
from omnimarket.models.delegation.model_escalation_transitions import (
    EnumEscalationCause,
)


@runtime_checkable
class ProtocolLocalTransportCause(Protocol):
    """Says what a failed provider call means for a local run."""

    def handle(
        self,
        failure_class: EnumDelegationFailureClass | None,
        *,
        retryable: bool,
        customer_route: bool,
        typed_refusal: bool,
        error_message: str = "",
        next_chosen_model_untried: bool = False,
        chosen_model_failure: EnumChosenModelFailure | None = None,
    ) -> EnumEscalationCause: ...
