# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one rule for who holds a pull request (OMN-28580).

A lane holds a pull request while a CLAIM of it names the request in its ``pr=`` cell, whatever started the lane and
whatever ticket the CLAIM carries: no TERMINAL of the lane followed it, and it is younger than a lane's life. A lane
whose stored line is read-only (``kind: analysis``) only reads: it holds no line that writes. A lane whose stored line declares
``second-lane-pr=`` the request is its second lane; every other lane writes to it.

A line that writes is held by any writer. A second lane's line is held by another second lane only, reading or writing,
so it starts beside the author.
"""

from __future__ import annotations

from datetime import datetime

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.gone_pr import (
    second_lane_prs,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    is_read_only,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_pr_holders import (
    ModelPrHolder,
    ModelPrHolders,
    ModelPrHoldersRequest,
)


class HandlerPrHolders:
    """Read the holders of every pull request from the CLAIMs that name one."""

    def handle(self, request: ModelPrHoldersRequest) -> ModelPrHolders:
        writers: dict[str, dict[str, None]] = {}
        seconds: dict[str, dict[str, None]] = {}
        readers: dict[str, dict[str, None]] = {}
        claims = (
            row for start in request.starts for row in request.digests[start]["claims"]
        )
        for lane, stamp, _, (_, _, _, cell) in claims:
            prs = [
                each.strip().rpartition("/")[2].lower()
                for each in cell.split(",")
                if "#" in each
            ]
            if not prs:
                continue
            try:
                at = datetime.fromisoformat(stamp)
            except ValueError:
                # A stamp that cannot be read counts as a lane that may be running.
                at = request.alive_since
            ended = request.ended_at.get(lane)
            if at < request.alive_since or (ended is not None and ended >= at):
                continue
            document = request.cache.document(lane) if request.cache else None
            cells = (document or "").split("\t")
            brief = cells[5].replace("\\n", "\n") if len(cells) > 5 else ""
            read_only = is_read_only(brief)
            declared = {pr.lower() for pr in second_lane_prs(brief)}
            for pr in prs:
                if read_only:
                    if pr in declared:
                        readers.setdefault(pr, {})[lane] = None
                else:
                    role = seconds if pr in declared else writers
                    role.setdefault(pr, {})[lane] = None
        return ModelPrHolders(
            holders={
                pr: ModelPrHolder(
                    writers=tuple(writers.get(pr, ())),
                    seconds=tuple(seconds.get(pr, ())),
                    readers=tuple(readers.get(pr, ())),
                )
                for pr in {*writers, *seconds, *readers}
            }
        )


__all__ = ["HandlerPrHolders"]
