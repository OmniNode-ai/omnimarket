# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Says which of the customer's chosen models a task asks next."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Protocol, runtime_checkable

from omnibase_core.models.delegation.wire.model_quality_gate import (
    ModelQualityRuleEvaluation,
)

from omnimarket.enums.enum_chosen_model_failure import EnumChosenModelFailure
from omnimarket.enums.enum_delegation_failure_class import (
    EnumDelegationFailureClass,
)
from omnimarket.models.model_cloud_quality_rule_evaluation import (
    ModelCloudQualityRuleEvaluation,
)


@runtime_checkable
class ProtocolCustomerModelList(Protocol):
    """Says which of the customer's chosen models a task asks next."""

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
        """The next model to ask and the retries used, or nothing when none is left."""

    def why(
        self, failure_class: EnumDelegationFailureClass | None, error_message: str
    ) -> EnumChosenModelFailure:
        """The reason, in the words of the customer, why a model gave no answer."""

    def name_the_models_tried(
        self, reason: str, failures: Mapping[str, EnumChosenModelFailure]
    ) -> str:
        """The reason with each model and its cause, when more than one was asked."""

    def name_every_model_asked(
        self, reason: str, failures: Mapping[str, EnumChosenModelFailure]
    ) -> str:
        """The same for a reason that names no model itself, so one model is named too."""

    def without_answer(
        self, failures: Mapping[str, EnumChosenModelFailure], *, answered_by: str
    ) -> ModelQualityRuleEvaluation | None:
        """The record of the models without an answer, or nothing when each answered."""

    def in_plain_words(
        self, record: ModelCloudQualityRuleEvaluation, answered_by: str | None
    ) -> tuple[str, ...]:
        """The record as lines for a person, or none when it is another rule."""
