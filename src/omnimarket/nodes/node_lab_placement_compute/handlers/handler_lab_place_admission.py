# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_lab_place_admission."""

from __future__ import annotations

from omnimarket.models.model_lab_place_admission import (
    EnumLabPlaceKept,
    EnumLabPlaceVerdict,
    ModelNodeLabPlaceAdmissionRequest,
    ModelNodeLabPlaceAdmissionResult,
)


class HandlerNodeLabPlaceAdmission:
    """Handler of the node."""

    def handle(
        self,
        request: ModelNodeLabPlaceAdmissionRequest,
    ) -> ModelNodeLabPlaceAdmissionResult:
        verdict_value = verdict(
            asks_start_now=request.asks_start_now,
            kept=request.kept,
            token_is_this_process=request.token_is_this_process,
            places_taken=request.places_taken,
            max_units=request.max_units,
            published=request.published,
            published_max_units=request.published_max_units,
            published_refusal=request.published_refusal,
        )
        return ModelNodeLabPlaceAdmissionResult(
            verdict=verdict_value,
        )


def verdict(
    asks_start_now: bool,
    kept: EnumLabPlaceKept,
    token_is_this_process: bool,
    places_taken: int,
    max_units: int,
    published: bool,
    published_max_units: int,
    published_refusal: str,
) -> EnumLabPlaceVerdict:
    """What the host does with one command addressed to it, decided in this order. pass when asks_start_now is False, whatever else holds. ignore when kept is passed. repeat when kept is refused_taken or refused_unknown. refuse_unknown when token_is_this_process is False. refuse_taken when published is False, or published_refusal is not the empty string, or places_taken is at least the smaller of max_units and published_max_units. Otherwise pass."""
    if not asks_start_now:
        return EnumLabPlaceVerdict.PASS
    if kept is EnumLabPlaceKept.PASSED:
        return EnumLabPlaceVerdict.IGNORE
    if (
        kept is EnumLabPlaceKept.REFUSED_TAKEN
        or kept is EnumLabPlaceKept.REFUSED_UNKNOWN
    ):
        return EnumLabPlaceVerdict.REPEAT
    if not token_is_this_process:
        return EnumLabPlaceVerdict.REFUSE_UNKNOWN
    if (
        not published
        or published_refusal != ""
        or places_taken >= min(max_units, published_max_units)
    ):
        return EnumLabPlaceVerdict.REFUSE_TAKEN
    return EnumLabPlaceVerdict.PASS
