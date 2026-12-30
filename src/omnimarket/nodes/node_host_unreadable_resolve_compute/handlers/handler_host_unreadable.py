# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Resolve the host-unreadable exception class in code (OMN-27076).

A throughput tick records why a host's pool read was UNREADABLE. The detector reads that recorded
cause from a row's evidence; the actor then acts on it:

- NO-ROUTE with an answering path the launching host verified (``answered=<host>:tcp``): record that
  path in the host row proposal, so the owner declares it;
- PROBE-UNREAD and UNREAD: the measurement failed, so the read is retried (up to ``max_retries``);
- NO-ROUTE with no answering path recorded but other paths declared in the host table: the read is
  retried through those paths (up to ``max_retries``); once spent, the host is marked out of placement
  and its recorded owner is named (OMN-27123), so the row is not a decision row;
- NO-ROUTE where every declared path was probed and none answered (``answered=none``), PROBE-UNREAD or
  UNREAD with the retry bound spent, or a cause not recognised: the case stays queued for the operator,
  as the control of a truly down host.

An unreadable read is never memory pressure: no action here frees a slot or reads load.
"""

import re

from omnimarket.models.model_host_unreadable import (
    EnumUnreadableAction,
    EnumUnreadableCause,
    ModelHostUnreadableDetection,
    ModelHostUnreadableOutcome,
    ModelHostUnreadableRequest,
    ModelHostUnreadableResolution,
    ModelHostUnreadableRow,
)

_CAUSE = re.compile(r"cause=([A-Z]+(?:-[A-Z]+)*)")
_CAUSE_UNREAD_PROSE = re.compile(r"cause of \S+ unread:")
_TARGET = re.compile(r"target=(\S+)")
_ANSWERED = re.compile(r"answered=(\S+)")
_PATHS = re.compile(r"paths=(\S+)")
_OWNER = re.compile(r"/ owner: (.+?)(?: \(.*\))?\s*$")
_CAUSES = {
    "NO-ROUTE": EnumUnreadableCause.NO_ROUTE,
    "PROBE-UNREAD": EnumUnreadableCause.PROBE_UNREAD,
    "UNREAD": EnumUnreadableCause.UNREAD,
}


def detect(row: ModelHostUnreadableRow) -> ModelHostUnreadableDetection:
    """Classify one row by the cause its evidence records."""
    cause = EnumUnreadableCause.UNCLASSIFIED
    match = _CAUSE.search(row.evidence)
    if match:
        cause = _CAUSES.get(match.group(1), EnumUnreadableCause.UNCLASSIFIED)
    elif _CAUSE_UNREAD_PROSE.search(row.evidence):
        cause = EnumUnreadableCause.UNREAD
    target = _TARGET.search(row.evidence)
    answered = _ANSWERED.search(row.evidence)
    answered_path = None
    if answered and answered.group(1) != "none":
        answered_path = answered.group(1).removesuffix(":tcp")
    paths = _PATHS.search(row.evidence)
    owner = _OWNER.search(row.evidence)
    return ModelHostUnreadableDetection(
        declared_paths=tuple(paths.group(1).split(",")) if paths else (),
        owner=owner.group(1).strip() if owner else None,
        answered_none=bool(answered and answered.group(1) == "none"),
        row_id=row.row_id,
        key=row.key,
        cause=cause,
        target=target.group(1) if target else None,
        answered_path=answered_path,
    )


def act(
    detection: ModelHostUnreadableDetection, retries_done: int, max_retries: int
) -> ModelHostUnreadableResolution:
    """Decide what to do with one detected row."""
    cause = detection.cause
    if cause is EnumUnreadableCause.NO_ROUTE:
        if detection.answered_path:
            return ModelHostUnreadableResolution(
                detection=detection,
                action=EnumUnreadableAction.RECORD_PATH,
                resolved_in_code=True,
                proposal=(
                    f"{detection.key}: declare {detection.answered_path} in the host row's paths; "
                    "the launching host verified it answers a connect on port 22. "
                    "The host is up; this is not memory pressure."
                ),
                reason="no route on the declared path while another path answers",
            )
        if detection.answered_none:
            return _queued(
                detection, "no route and no path answered: the host may be down"
            )
        if detection.declared_paths and retries_done < max_retries:
            return ModelHostUnreadableResolution(
                detection=detection,
                action=EnumUnreadableAction.RETRY_OTHER_PATHS,
                resolved_in_code=True,
                proposal=(
                    f"{detection.key}: read the host again through its other declared paths "
                    f"({', '.join(detection.declared_paths)}) on the next tick; "
                    "the declared path timed out, which says nothing of its load or memory."
                ),
                reason="no route on the declared path; the host table declares other paths",
            )
        if detection.owner:
            return ModelHostUnreadableResolution(
                detection=detection,
                action=EnumUnreadableAction.MARK_OUT_OF_PLACEMENT,
                resolved_in_code=True,
                proposal=(
                    f"{detection.key}: mark the host out of placement until a read returns; "
                    f"owner: {detection.owner}, who declares a reachable path in the host's row. "
                    "This is not memory pressure."
                ),
                reason="no declared path answers and the host row names its owner",
            )
        return _queued(detection, "no route, no answering path and no owner recorded")
    if cause in (EnumUnreadableCause.PROBE_UNREAD, EnumUnreadableCause.UNREAD):
        if retries_done >= max_retries:
            return _queued(detection, f"read still unread after {retries_done} retries")
        return ModelHostUnreadableResolution(
            detection=detection,
            action=EnumUnreadableAction.RETRY_READ,
            resolved_in_code=True,
            proposal=(
                f"{detection.key}: read the host again on the next tick; "
                "the read failed, which says nothing of its load or memory."
            ),
            reason="the measurement failed, not the host",
        )
    return _queued(detection, "cause not recorded in the evidence")


def _queued(
    detection: ModelHostUnreadableDetection, reason: str
) -> ModelHostUnreadableResolution:
    return ModelHostUnreadableResolution(
        detection=detection,
        action=EnumUnreadableAction.QUEUE_FOR_OPERATOR,
        resolved_in_code=False,
        proposal=f"{detection.key}: left for the operator.",
        reason=reason,
    )


class HandlerHostUnreadable:
    def handle(self, request: ModelHostUnreadableRequest) -> ModelHostUnreadableOutcome:
        return ModelHostUnreadableOutcome(
            resolutions=tuple(
                act(
                    detect(row),
                    request.retries_done.get(row.row_id, 0),
                    request.max_retries,
                )
                for row in request.rows
            )
        )
