# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Known-bad and known-good samples of the lab rollout decision (OMN-27589).

A namespace running an older build than the newest registry tag is refused: the decision rolls it and raises the
staleness alarm. A namespace on the newest build is admitted: no roll, no alarm. The age limit is a request field the
caller reads from the settings store; no sample hard-codes the production value.
"""

from __future__ import annotations

from datetime import UTC, datetime

from omnimarket.handlers.lab_rollout_decision import decide_lab_rollout
from omnimarket.models.lab_rollout.model_lab_rollout_decision import (
    EnumRolloutAlarmKind,
    ModelLabRolloutDecisionRequest,
    ModelWorkloadImage,
)

NEWEST = "20261215T1800Z-aaaaaaaa"
OLDER = "20261213T0900Z-bbbbbbbb"
NOW = datetime(2026, 12, 15, 19, 0, tzinfo=UTC)
LIMIT_FROM_SETTINGS = 6


def _request(running: str) -> ModelLabRolloutDecisionRequest:
    return ModelLabRolloutDecisionRequest(
        registry_tags=(OLDER, NEWEST),
        workload_images=(ModelWorkloadImage(image="runtime", tag=running),),
        now=NOW,
        namespace="sample-namespace",
        max_age_hours=LIMIT_FROM_SETTINGS,
    )


def test_known_bad_namespace_on_older_build_is_refused() -> None:
    result = decide_lab_rollout(_request(OLDER))
    assert result.roll is not None
    assert (result.roll.from_tag, result.roll.to_tag) == (OLDER, NEWEST)
    assert [a.kind for a in result.alarms] == [EnumRolloutAlarmKind.STALE_IMAGE]


def test_known_good_namespace_on_current_build_is_admitted() -> None:
    result = decide_lab_rollout(_request(NEWEST))
    assert result.roll is None
    assert result.alarms == ()
