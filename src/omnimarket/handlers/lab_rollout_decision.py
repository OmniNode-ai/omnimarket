# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Decide the lab rollout from the registry tags, the running images and the clock (OMN-27589).

Pure: no clock read, no I/O. A tag is YYYYMMDDTHHMM[SS]Z-sha8; its build time is the stamp in it. The merge build
stamps seconds (``%Y%m%dT%H%M%SZ``) and a hand-pushed tag does not; both parse, and a tag of any other shape is not
ranked. The newest tag is the
latest build time (equal times break by the larger sha8). At most one roll is returned, from the oldest running tag
that differs from the newest. An image whose tag was built more than max_age_hours before now, or whose tag the
registry no longer lists, raises an alarm.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

from omnimarket.models.lab_rollout.model_lab_rollout_decision import (
    EnumRolloutAlarmKind,
    ModelLabRolloutDecisionRequest,
    ModelLabRolloutDecisionResult,
    ModelRoll,
    ModelRolloutAlarm,
)

_TAG = re.compile(r"^(\d{8}T\d{4})(\d{2})?Z-([0-9a-f]{8})$")
_STAMPED = re.compile(r"^(\d{8}T\d{4})(\d{2})?Z-")
_STAMP = "%Y%m%dT%H%M%S"
_OLDEST = datetime.min.replace(tzinfo=UTC)


def parse_build_tag(tag: str) -> tuple[datetime, str] | None:
    """The UTC build time and the 8-hex commit a tag names, or None when the tag is not of the declared shape.

    Both stamps are accepted: ``YYYYMMDDTHHMMZ-<8 hex>`` and ``YYYYMMDDTHHMMSSZ-<8 hex>``.
    """
    match = _TAG.match(tag)
    if match is None:
        return None
    try:
        stamp = datetime.strptime(
            match.group(1) + (match.group(2) or "00"), _STAMP
        ).replace(tzinfo=UTC)
    except ValueError:
        return None
    return stamp, match.group(3)


def build_time(tag: str) -> datetime | None:
    """The UTC build time a tag names, or None when the tag is not of the declared shape."""
    parsed = parse_build_tag(tag)
    return None if parsed is None else parsed[0]


def pin_age(tag: str, now: datetime) -> timedelta | None:
    """How long before ``now`` a pinned tag was built, or None when the tag does not start with a build stamp.

    Wider than ``build_time``: a hand-built tag (``<stamp>Z-28116-<sha>-<sha>``) is never ranked for a roll, and is
    still a pin with an age (OMN-28116).
    """
    match = _STAMPED.match(tag)
    if match is None:
        return None
    try:
        stamp = datetime.strptime(
            match.group(1) + (match.group(2) or "00"), _STAMP
        ).replace(tzinfo=UTC)
    except ValueError:
        return None
    return now.astimezone(UTC) - stamp


def decide_lab_rollout(
    request: ModelLabRolloutDecisionRequest,
) -> ModelLabRolloutDecisionResult:
    """Newest tag, at most one roll, and the staleness alarms."""
    valid = [
        (stamp, tag)
        for tag in request.registry_tags
        if (stamp := build_time(tag)) is not None
    ]
    newest_tag = (
        max(valid, key=lambda p: (p[0], p[1].rsplit("-", 1)[1]))[1] if valid else None
    )

    roll: ModelRoll | None = None
    if newest_tag is not None:
        differing = [w.tag for w in request.workload_images if w.tag != newest_tag]
        if differing:
            oldest = min(differing, key=lambda t: (build_time(t) or _OLDEST, t))
            roll = ModelRoll(
                namespace=request.namespace, from_tag=oldest, to_tag=newest_tag
            )

    limit = timedelta(hours=request.max_age_hours)
    listed = set(request.registry_tags)
    alarms: list[ModelRolloutAlarm] = []
    for image in request.workload_images:
        built = build_time(image.tag)
        if built is not None and request.now.astimezone(UTC) - built > limit:
            alarms.append(
                ModelRolloutAlarm(
                    kind=EnumRolloutAlarmKind.STALE_IMAGE,
                    image=image.image,
                    tag=image.tag,
                    detail=f"built more than {request.max_age_hours} h before now",
                )
            )
        if image.tag not in listed:
            alarms.append(
                ModelRolloutAlarm(
                    kind=EnumRolloutAlarmKind.TAG_ABSENT_FROM_REGISTRY,
                    image=image.image,
                    tag=image.tag,
                    detail="the registry does not list this tag",
                )
            )
    alarms.sort(key=lambda a: (a.image, a.kind.value))
    return ModelLabRolloutDecisionResult(
        newest_tag=newest_tag, roll=roll, alarms=tuple(alarms)
    )


__all__: list[str] = ["build_time", "decide_lab_rollout", "pin_age"]
