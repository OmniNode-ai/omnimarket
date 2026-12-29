# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a failed provider call means for a run on the user's own computer.

It moved here from ``port_local_delegation_dispatch`` with OMN-28736.
"""

from __future__ import annotations

from omnimarket.enums.enum_chosen_model_failure import EnumChosenModelFailure
from omnimarket.enums.enum_delegation_failure_class import (
    EnumDelegationFailureClass,
)
from omnimarket.models.delegation.model_escalation_transitions import (
    EnumEscalationCause,
)


class HandlerLocalTransportCause:
    """Names the cause that the task class's declared lists turn into a transition."""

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
    ) -> EnumEscalationCause:
        """Classify a failed provider call on the local port (OMN-21213).

        A customer's own route re-asks the same backend within its declared budget
        for any retryable failure, so every retryable class is transient there; a
        typed account or model refusal ends it, since a customer has no house
        fallback (INV-068). A house route names a timeout and a rate limit, and
        moves on any other retryable class once its retry budget of zero is spent.
        A task that is too long for a model is not sent to it again (OMN-26620 AC208).
        Nor is it sent again to a model that is not offered to the customer's key or
        that refused the request, when the next model they chose for that key was
        not asked yet: that one is asked, with the repeats still unspent (OMN-28736).
        """
        if (
            customer_route
            and next_chosen_model_untried
            and chosen_model_failure
            in (
                EnumChosenModelFailure.NOT_OFFERED,
                EnumChosenModelFailure.REQUEST_REFUSED,
            )
        ):
            return EnumEscalationCause.RETRY_BUDGET_SPENT
        no_answer = (
            failure_class is EnumDelegationFailureClass.INVALID_JSON
            and error_message.strip().lower()
            in {
                "api returned empty choices array",
                "api returned empty content array",
                "api returned empty message content",
            }
        )
        if (not no_answer and not retryable) or (customer_route and typed_refusal):
            return EnumEscalationCause.NON_RETRYABLE_FAILURE
        if failure_class is EnumDelegationFailureClass.CONTEXT_TOO_LARGE:
            return EnumEscalationCause.RETRY_BUDGET_SPENT
        if customer_route:
            return EnumEscalationCause.TRANSIENT_PROVIDER_ERROR
        if failure_class is EnumDelegationFailureClass.TIMEOUT:
            return EnumEscalationCause.RUNG_TIMEOUT
        if failure_class is EnumDelegationFailureClass.RATE_LIMITED:
            return EnumEscalationCause.RATE_LIMITED
        return EnumEscalationCause.TRANSIENT_PROVIDER_ERROR


__all__ = ["HandlerLocalTransportCause"]
