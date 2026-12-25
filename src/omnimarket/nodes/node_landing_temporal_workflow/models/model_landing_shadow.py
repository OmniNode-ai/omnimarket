# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed inputs and outputs of the landing shadow run: the decision compared tick by tick, never acted on.

An action is written ``<kind>:<subject>``, the same key the act step uses, so a shadow report and a pass read alike.
"""

from __future__ import annotations

from collections.abc import Iterable

from pydantic import BaseModel, ConfigDict, Field

LIVE_RECOMPUTED = "recomputed"
LIVE_RECORDED = "recorded"
MIN_SHADOW_TICKS = 6


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelLandingShadowTickRequest(_Frozen):
    """One tick: the recorded snapshot (the controller's facts as JSON), and the live decision when it was recorded.

    ``live_actions`` is None when the live decide function is to be run on the snapshot here; a recorded tuple (even an
    empty one) is the live controller's own answer for that snapshot and is compared as it stands.
    """

    tick: int = Field(ge=1)
    facts_json: str = Field(min_length=2)
    fair_share: bool = False
    live_actions: tuple[str, ...] | None = None


class ModelLandingShadowTickAnswer(_Frozen):
    """The shadow decision and the live decision for one tick, and where they differ."""

    tick: int = Field(ge=1)
    match: bool
    shadow_actions: tuple[str, ...]
    live_actions: tuple[str, ...]
    only_shadow: tuple[str, ...] = ()
    only_live: tuple[str, ...] = ()
    live_source: str = LIVE_RECOMPUTED


class ModelLandingShadowReport(_Frozen):
    """How many ticks were decided, how many matched, and every tick that differed."""

    ticks: int = Field(ge=0)
    matched: int = Field(ge=0)
    differing: tuple[ModelLandingShadowTickAnswer, ...] = ()


class ModelLandingShadowPlan(_Frozen):
    """A shadow run: the tick step command, the recorded snapshot file, how many ticks, the retry limit."""

    step: tuple[str, ...] = Field(min_length=1)
    snapshot_path: str = Field(min_length=1)
    ticks: int = Field(default=MIN_SHADOW_TICKS, ge=MIN_SHADOW_TICKS)
    fair_share: bool = False
    step_timeout_seconds: int = Field(default=600, gt=0)
    step_max_attempts: int = Field(default=3, gt=0, le=20)


class ModelLandingShadowStepInput(_Frozen):
    """What one shadow tick step reads on stdin."""

    step_key: str = Field(min_length=1)
    tick: int = Field(ge=1)
    snapshot_path: str = Field(min_length=1)
    fair_share: bool = False


def build_report(
    answers: Iterable[ModelLandingShadowTickAnswer],
) -> ModelLandingShadowReport:
    """Count the ticks and the matches, and keep every tick whose decisions differ."""
    done = tuple(answers)
    return ModelLandingShadowReport(
        ticks=len(done),
        matched=sum(1 for a in done if a.match),
        differing=tuple(a for a in done if not a.match),
    )
