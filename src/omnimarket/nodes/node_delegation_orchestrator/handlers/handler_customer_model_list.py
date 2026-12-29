# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which of the customer's chosen models a task asks next (OMN-28736).

A model the provider does not offer to this key is passed by, not the end of the task.
Once the list is used up, a model that was only busy is asked again, first choice first,
within the same retry limit.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping

from omnimarket.enums.enum_delegation_failure_class import (
    EnumDelegationFailureClass,
)

_REASON_WORDS: Mapping[EnumDelegationFailureClass, str] = {
    EnumDelegationFailureClass.PROVIDER_MODEL_NOT_FOUND: "not offered to this key",
    EnumDelegationFailureClass.MODEL_UNAVAILABLE: "busy",
    EnumDelegationFailureClass.RATE_LIMITED: "over its limit",
    EnumDelegationFailureClass.TIMEOUT: "no answer in time",
    EnumDelegationFailureClass.CONTEXT_TOO_LARGE: "the task is too long for it",
    EnumDelegationFailureClass.PROVIDER_AUTH_FAILED: "the key was refused",
    EnumDelegationFailureClass.PROVIDER_ACCOUNT_REFUSED: "the account was refused",
    EnumDelegationFailureClass.PROVIDER_BILLING: "no balance left",
}


class HandlerCustomerModelList:
    """Walks the customer's list forward once, then asks the busy models again."""

    def handle(
        self,
        models: tuple[str, ...],
        *,
        asked: str,
        refused_models: Collection[str],
        key_refused: bool,
        is_blocked: Callable[[str], bool],
        retries_used: int,
        max_retries: int,
    ) -> tuple[str, int] | None:
        """The next model and the retries then used, or ``None`` when none is left.

        ``refused_models`` are the ones this provider does not offer to this key; none
        of them is asked twice. A refused key is refused for every model, so
        ``key_refused`` never moves on to another one.
        """
        if asked not in models:
            return None
        if key_refused:
            models = (asked,)
        after = models.index(asked) + 1

        def first_usable(names: tuple[str, ...]) -> str | None:
            return next(
                (m for m in names if m not in refused_models and not is_blocked(m)),
                None,
            )

        # The list is walked forward once. A retry already spent means it is used up.
        if retries_used == 0:
            forward = first_usable(models[after:])
            if forward is not None:
                return forward, 0
        again = first_usable(models[after:] + models[:after])
        if again is None or retries_used >= max_retries:
            return None
        return again, retries_used + 1

    def name_the_models_tried(
        self, reason: str, failures: Mapping[str, EnumDelegationFailureClass]
    ) -> str:
        """Add each chosen model's own reason when more than one was asked."""
        if len(failures) < 2:
            return reason
        tried = "; ".join(
            f"{model}: {_REASON_WORDS.get(cause, 'no usable answer')}"
            for model, cause in failures.items()
        )
        return f"{reason} Models tried: {tried}."


__all__ = ["HandlerCustomerModelList"]
