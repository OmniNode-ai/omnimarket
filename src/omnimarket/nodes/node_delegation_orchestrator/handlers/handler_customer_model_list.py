# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which of the customer's chosen models a task asks next (OMN-28736).

A model the provider does not offer to this key is passed by, not the end of the task.
Once the list is used up, a model whose failure was temporary is asked again, first
choice first, within the same retry limit.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping

from omnibase_core.models.delegation.wire.model_quality_gate import (
    ModelQualityRuleEvaluation,
)

from omnimarket.enums.enum_chosen_model_failure import (
    CHOSEN_MODELS_WITHOUT_ANSWER_RULE,
    EnumChosenModelFailure,
)
from omnimarket.enums.enum_delegation_failure_class import (
    EnumDelegationFailureClass,
)
from omnimarket.inference.provider_finish_reason import (
    TRUNCATED_RESPONSE_FAILURE_MARKER,
)
from omnimarket.inference.provider_response_error import (
    IN_BODY_ERROR_MESSAGE_PREFIX,
    failure_class_for_status,
)
from omnimarket.models.model_cloud_quality_rule_evaluation import (
    ModelCloudQualityRuleEvaluation,
)

#: Asking the same model again can help only after one of these.
_TEMPORARY: frozenset[EnumChosenModelFailure] = frozenset(
    {
        EnumChosenModelFailure.BUSY,
        EnumChosenModelFailure.OVER_ITS_LIMIT,
        EnumChosenModelFailure.NO_ANSWER_IN_TIME,
        EnumChosenModelFailure.NO_USABLE_ANSWER,
    }
)

#: The provider's own refusals, which the failure class already names for certain.
_REFUSALS: Mapping[EnumDelegationFailureClass, EnumChosenModelFailure] = {
    EnumDelegationFailureClass.PROVIDER_MODEL_NOT_FOUND: (
        EnumChosenModelFailure.NOT_OFFERED
    ),
    EnumDelegationFailureClass.PROVIDER_AUTH_FAILED: EnumChosenModelFailure.KEY_REFUSED,
    EnumDelegationFailureClass.PROVIDER_ACCOUNT_REFUSED: (
        EnumChosenModelFailure.ACCOUNT_REFUSED
    ),
    EnumDelegationFailureClass.PROVIDER_BILLING: EnumChosenModelFailure.NO_BALANCE,
}
_FAILURES: Mapping[EnumDelegationFailureClass, EnumChosenModelFailure] = {
    **_REFUSALS,
    EnumDelegationFailureClass.MODEL_UNAVAILABLE: EnumChosenModelFailure.BUSY,
    EnumDelegationFailureClass.RATE_LIMITED: EnumChosenModelFailure.OVER_ITS_LIMIT,
    EnumDelegationFailureClass.TIMEOUT: EnumChosenModelFailure.NO_ANSWER_IN_TIME,
    EnumDelegationFailureClass.CONTEXT_TOO_LARGE: EnumChosenModelFailure.TASK_TOO_LONG,
}

#: How the two call steps write the status that the provider answered, then its text.
_ANSWERED_STATUS = re.compile(
    r"(?:provider HTTP |(?:Client|Server) error ')(?P<status>\d{3})\b"
    r"(?:.*?(?:response_body=|provider response: )(?P<text>.*))?",
    re.DOTALL,
)
#: How they write an error that came inside a 200, with the status that it names.
_STATUS_IN_A_200 = re.compile(
    rf"^{re.escape(IN_BODY_ERROR_MESSAGE_PREFIX)}: "
    r"(?P<text>.*) \(provider code (?P<status>[45]\d\d)\b[^()]*\)$",
    re.DOTALL,
)
_NO_ANSWER_IN_TIME_STATUSES = frozenset({408, 504})
#: 409 and 425 ask the caller to try again.
_BUSY_STATUSES = frozenset({409, 425})

_WORDS: Mapping[EnumChosenModelFailure, str] = {
    EnumChosenModelFailure.NOT_OFFERED: "not offered to this key",
    EnumChosenModelFailure.BUSY: "busy",
    EnumChosenModelFailure.OVER_ITS_LIMIT: "over its limit",
    EnumChosenModelFailure.NO_ANSWER_IN_TIME: "no answer in time",
    EnumChosenModelFailure.TASK_TOO_LONG: "the task is too long for it",
    EnumChosenModelFailure.ANSWER_CUT: "its answer was cut at the length limit",
    EnumChosenModelFailure.REQUEST_REFUSED: "it refused this request",
    EnumChosenModelFailure.KEY_REFUSED: "the key was refused",
    EnumChosenModelFailure.ACCOUNT_REFUSED: "the account was refused",
    EnumChosenModelFailure.NO_BALANCE: "no balance left",
    EnumChosenModelFailure.NO_USABLE_ANSWER: "no usable answer",
}


class HandlerCustomerModelList:
    """Walks the customer's list forward once, then asks the busy models again."""

    def handle(
        self,
        models: tuple[str, ...],
        *,
        asked: str,
        failures: Mapping[str, EnumChosenModelFailure],
        is_blocked: Callable[[str], bool],
        retries_used: int,
        max_retries: int,
    ) -> tuple[str, int] | None:
        """The next model and the retries then used, or ``None`` when none is left.

        ``failures`` holds why each model last gave no answer. One with no entry was
        not asked, or was asked before the run recorded reasons.
        """
        if asked not in models:
            return None
        after = models.index(asked) + 1

        def first_usable(names: tuple[str, ...]) -> str | None:
            return next(
                (
                    m
                    for m in names
                    if (m not in failures or failures[m] in _TEMPORARY)
                    and not is_blocked(m)
                ),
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

    def why(
        self, failure_class: EnumDelegationFailureClass | None, error_message: str
    ) -> EnumChosenModelFailure:
        """Why one model gave no answer, from its failure class and error text.

        The status the provider answered comes before the class: the cloud names a 413
        and a 502 alike ``unknown``, and a long body that was cut ``context_too_large``.
        """
        if TRUNCATED_RESPONSE_FAILURE_MARKER in error_message.lower():
            return EnumChosenModelFailure.ANSWER_CUT
        if failure_class is not None and failure_class in _REFUSALS:
            return _REFUSALS[failure_class]
        answered = _STATUS_IN_A_200.search(error_message) or _ANSWERED_STATUS.search(
            error_message
        )
        if answered is not None:
            status = int(answered["status"])
            by_status = failure_class_for_status(status, answered["text"])
            if by_status is not None:
                return _FAILURES[by_status]
            if status in _NO_ANSWER_IN_TIME_STATUSES:
                return EnumChosenModelFailure.NO_ANSWER_IN_TIME
            if status >= 500 or status in _BUSY_STATUSES:
                return EnumChosenModelFailure.BUSY
            return EnumChosenModelFailure.REQUEST_REFUSED
        if failure_class is None:
            return EnumChosenModelFailure.NO_USABLE_ANSWER
        return _FAILURES.get(failure_class, EnumChosenModelFailure.NO_USABLE_ANSWER)

    def name_the_models_tried(
        self, reason: str, failures: Mapping[str, EnumChosenModelFailure]
    ) -> str:
        """Add each chosen model's own reason when more than one was asked."""
        if len(failures) < 2:
            return reason
        return self.name_every_model_asked(reason, failures)

    def name_every_model_asked(
        self, reason: str, failures: Mapping[str, EnumChosenModelFailure]
    ) -> str:
        """The same for a reason that names no model itself, so one model is named too."""
        if not failures:
            return reason
        return f"{reason} Models tried: {_each_with_its_reason(failures)}."

    def without_answer(
        self, failures: Mapping[str, EnumChosenModelFailure], *, answered_by: str
    ) -> ModelQualityRuleEvaluation | None:
        """The record that an answered task keeps of the other models it asked.

        It is a scored rule because the receipt already carries those. It is added after
        the verdict, so it changes no score. ``None`` when no other model was asked.
        """
        others = {m: why for m, why in failures.items() if m != answered_by}
        if not others:
            return None
        return ModelQualityRuleEvaluation(
            rule=CHOSEN_MODELS_WITHOUT_ANSWER_RULE,
            enforcement="scored",
            passed=False,
            detail=_each_with_its_reason(others),
        )

    def in_plain_words(
        self, record: ModelCloudQualityRuleEvaluation, answered_by: str | None
    ) -> tuple[str, ...]:
        """That record as a person reads it: a fact about a good answer, not a FAIL.

        Which model answered, and why each one asked before it did not. Nothing for the
        record of any other rule.
        """
        if record.rule != CHOSEN_MODELS_WITHOUT_ANSWER_RULE or not record.detail:
            return ()
        return (
            f"{answered_by or 'Another model'} answered. "
            "Asked before it, without an answer:",
            *(f"  {each}" for each in record.detail.split("; ")),
        )


def _each_with_its_reason(failures: Mapping[str, EnumChosenModelFailure]) -> str:
    return "; ".join(f"{model}: {_WORDS[why]}" for model, why in failures.items())


__all__ = ["HandlerCustomerModelList"]
