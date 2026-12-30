# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Decide whether the lab dev build has an omnimarket dev head to build (OMN-27641).

Pure: no clock read, no I/O. A head is built when no build of ours records it together with the same pinned commits
and the same infra runtime base. A build is pushed under ``<UTC stamp>-<head sha8>``, the shape
``omnimarket.handlers.lab_rollout_decision`` ranks, so the lab rollout moves the lab dev namespace to it on its own tick. The
runtime and onex-api images ship under one tag, so a base with no onex-api image of its own tag holds the build.

The lab base build lays an infra runtime base for each infra dev head. While the head has none, the dev build waits,
so a merge to each of the two repositories gives one build and one roll, not two (OMN-27109). The wait is measured from
the head's commit time and ends after the declared seconds, so a base build that failed cannot stop the dev build.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from datetime import UTC, datetime

from omnimarket.models.lab_dev_build import (
    EnumDevBuildAction,
    ModelLabDevBuildDecisionRequest,
    ModelLabDevBuildDecisionResult,
)

_COMMIT = re.compile(r"^[0-9a-f]{40}$")
STAMP_FORMAT = "%Y%m%dT%H%M%SZ"
PIN_END_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_PIN_FIELDS = 2


class LabDevBuildError(RuntimeError):
    """A read or a declaration the build cannot go on from; the job fails and says why."""


def parse_extras(text: str, now: datetime) -> tuple[str, ...]:
    """The commits laid over dev while their pin stands: ``<40-hex sha> <UTC end time>`` per line.

    A malformed line is a refusal, never a skip: a pin read wrong would drop the commit it exists to keep.
    """
    kept: list[str] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        fields = line.split()
        if len(fields) != _PIN_FIELDS or not _COMMIT.match(fields[0]):
            msg = f"extras line {number} is not '<40-hex sha> <UTC end time>'"
            raise LabDevBuildError(msg)
        try:
            ends = datetime.strptime(fields[1], PIN_END_FORMAT).replace(tzinfo=UTC)
        except ValueError:
            msg = f"extras line {number} has an end time that is not {PIN_END_FORMAT}"
            raise LabDevBuildError(msg) from None
        if ends > now:
            kept.append(fields[0])
    return tuple(kept)


def extras_fingerprint(extras: Sequence[str]) -> str:
    """A short order-free identity of the pinned commits; ``-`` when there are none."""
    if not extras:
        return "-"
    return hashlib.sha256(",".join(sorted(extras)).encode()).hexdigest()[:16]


def decide_lab_dev_build(
    request: ModelLabDevBuildDecisionRequest,
) -> ModelLabDevBuildDecisionResult:
    """Build a head not yet built with this base and these pinned commits; skip one that is.

    Hold when the base has no onex-api image; wait while the infra head's base is still to come.
    """
    if request.base_tag not in request.api_tags:
        return ModelLabDevBuildDecisionResult(
            action=EnumDevBuildAction.HOLD,
            reason=(
                f"the base {request.base_tag} has no onex-api image of that tag, "
                "so the pair cannot be built"
            ),
            head=request.head,
            tag="",
            base_tag=request.base_tag,
            extras=request.extras,
        )
    infra = request.infra
    if (
        infra is not None
        and not any(tag.endswith(f"-{infra.head}") for tag in infra.base_tags)
        and (request.now - infra.head_committed_at).total_seconds() < infra.wait_seconds
    ):
        return ModelLabDevBuildDecisionResult(
            action=EnumDevBuildAction.WAIT,
            reason=f"the infra base of {infra.head[:10]} is not pushed yet",
            head=request.head,
            tag="",
            base_tag=request.base_tag,
            extras=request.extras,
        )
    built = request.newest_build
    if (
        built is not None
        and built.head == request.head
        and built.extras == extras_fingerprint(request.extras)
        and built.base == request.base_tag
    ):
        return ModelLabDevBuildDecisionResult(
            action=EnumDevBuildAction.SKIP,
            reason=f"already built as {built.tag}",
            head=request.head,
            tag=built.tag,
            base_tag=request.base_tag,
            extras=request.extras,
        )
    stamp = request.now.astimezone(UTC).strftime(STAMP_FORMAT)
    return ModelLabDevBuildDecisionResult(
        action=EnumDevBuildAction.BUILD,
        reason=f"dev head {request.head[:10]} is not built",
        head=request.head,
        tag=f"{stamp}-{request.head[:8]}",
        base_tag=request.base_tag,
        extras=request.extras,
    )


__all__: list[str] = [
    "LabDevBuildError",
    "decide_lab_dev_build",
    "extras_fingerprint",
    "parse_extras",
]
