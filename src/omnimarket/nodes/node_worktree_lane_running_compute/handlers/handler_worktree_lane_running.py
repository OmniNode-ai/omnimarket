# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Decide whether a worktree lane still runs from ledger and host facts (OMN-28798)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from omnimarket.nodes.node_worktree_lane_running_compute.models.model_worktree_lane_running import (
    EnumWorktreeLaneState,
    ModelWorktreeLaneRunningRequest,
    ModelWorktreeLaneRunningResult,
)

_STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_IGNORED_SUCCESSORS = frozenset({"", "none", "none-needed", "-"})


@dataclass
class _Row:
    stamp: str
    kind: str
    cells: dict[str, str] = field(default_factory=dict)

    @property
    def lane(self) -> str | None:
        return self.cells.get("lane")


def _parse(row: str) -> _Row | None:
    parts = [part.strip() for part in row.split("|")]
    if (
        len(parts) < 2
        or not _STAMP.match(parts[0])
        or parts[1] not in ("CLAIM", "TERMINAL")
    ):
        return None
    cells: dict[str, str] = {}
    for part in parts[2:]:
        if "=" in part:
            key, value = part.split("=", 1)
            cells.setdefault(key.strip(), value.strip())
    return _Row(stamp=parts[0], kind=parts[1], cells=cells)


class HandlerWorktreeLaneRunning:
    """Pure decision: no I/O, no clock, no environment."""

    def handle(
        self, request: ModelWorktreeLaneRunningRequest
    ) -> ModelWorktreeLaneRunningResult:
        folder = request.folder

        def result(
            state: EnumWorktreeLaneState, keep: bool, reason: str
        ) -> ModelWorktreeLaneRunningResult:
            return ModelWorktreeLaneRunningResult(
                folder=folder, state=state, keep=keep, reason=reason
            )

        # Rule 1
        if (
            request.claim_read_refusal
            or not request.claim_rows
            or request.claim_rows_age_seconds is None
            or request.claim_rows_age_seconds > request.claim_rows_max_age_seconds
            or request.lane_has_process is None
            or request.unfinished_receipt_lanes is None
        ):
            return result(
                EnumWorktreeLaneState.UNKNOWN,
                True,
                "ledger or host facts missing or stale",
            )

        parsed: list[_Row | None] = [_parse(row) for row in request.claim_rows]

        # Rule 2: any row naming folder via lane= cell with invalid stamp/type
        for raw, row in zip(request.claim_rows, parsed, strict=True):
            if row is None:
                # Check raw cells for lane=<folder> regardless of position
                for part in raw.split("|"):
                    if part.strip() == f"lane={folder}":
                        return result(
                            EnumWorktreeLaneState.UNKNOWN,
                            True,
                            "unreadable row names the lane",
                        )
        rows: list[_Row] = [r for r in parsed if r is not None]
        rows_by_lane: dict[str, list[_Row]] = {}
        for row in rows:
            lane_name = row.lane
            if lane_name is None:
                continue
            rows_by_lane.setdefault(lane_name, []).append(row)

        def by_lane(lane: str) -> list[_Row]:
            return rows_by_lane.get(lane, [])

        def latest_claim(lane: str) -> _Row | None:
            claims = [r for r in by_lane(lane) if r.kind == "CLAIM"]
            return max(claims, key=lambda r: r.stamp) if claims else None

        def is_open(lane: str) -> bool:
            claim = latest_claim(lane)
            if claim is None:
                return False
            return not any(
                r.kind == "TERMINAL" and r.stamp > claim.stamp for r in by_lane(lane)
            )

        # Rule 4
        if is_open(folder):
            return result(EnumWorktreeLaneState.RUNNING, True, "lane has an open claim")

        # Rule 5: other open lanes whose latest CLAIM points back
        for lane in rows_by_lane:
            if lane == folder:
                continue
            if not is_open(lane):
                continue
            claim = latest_claim(lane)
            if claim is not None and (
                claim.cells.get("successor-of") == folder
                or claim.cells.get("resumes") == folder
            ):
                return result(
                    EnumWorktreeLaneState.RUNNING,
                    True,
                    "an open lane resumes this lane",
                )

        # Rule 6
        if request.lane_has_process or folder in request.unfinished_receipt_lanes:
            if any(r.kind == "TERMINAL" for r in by_lane(folder)):
                return result(
                    EnumWorktreeLaneState.UNKNOWN,
                    True,
                    "host activity contradicts a terminal row",
                )
            return result(
                EnumWorktreeLaneState.RUNNING, True, "host shows activity for the lane"
            )

        # Rule 7
        terminals = [r for r in by_lane(folder) if r.kind == "TERMINAL"]
        if terminals:
            latest_terminal = max(terminals, key=lambda r: r.stamp)
            successor = latest_terminal.cells.get("successor", "")
            if successor not in _IGNORED_SUCCESSORS:
                if not by_lane(successor):
                    return result(
                        EnumWorktreeLaneState.UNKNOWN,
                        True,
                        "named successor has no ledger rows",
                    )
                if is_open(successor):
                    return result(
                        EnumWorktreeLaneState.RUNNING, True, "named successor is open"
                    )

        # Rule 8
        if by_lane(folder):
            return result(
                EnumWorktreeLaneState.ENDED,
                False,
                "lane has ledger rows and no open claim",
            )
        return result(
            EnumWorktreeLaneState.NOT_A_LANE, False, "no ledger rows name this folder"
        )
