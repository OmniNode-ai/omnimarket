# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane closeout summary stays under 4,000 characters however many trees a lane made."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest
from pydantic import BaseModel

from omnimarket.models.lane_closeout.enum_lane_guard_verdict import (
    EnumLaneGuardVerdict as Verdict,
)
from omnimarket.models.lane_closeout.model_lane_closeout_request import (
    ModelLaneCloseoutRequest,
)
from omnimarket.models.lane_closeout.model_lane_closeout_result import (
    ModelLaneCloseoutResult,
)
from omnimarket.models.lane_closeout.model_lane_closeout_run_request import (
    ModelLaneCloseoutRunRequest,
)
from omnimarket.models.lane_closeout.model_lane_tree_inventory_request import (
    ModelLaneTreeInventoryRequest,
)
from omnimarket.models.lane_closeout.model_lane_tree_inventory_result import (
    ModelLaneTreeInventoryResult,
)
from omnimarket.models.lane_closeout.model_lane_tree_line import ModelLaneTreeLine
from omnimarket.nodes.node_lane_closeout_orchestrator.handlers import (
    handler_lane_closeout_run as module,
)

pytestmark = pytest.mark.unit

SUMMARY_LIMIT = 4000
TREES = 60


class _Edge:
    def __init__(self, lane_dir: Path, node: str) -> None:
        self._lane_dir = lane_dir
        self._node = node

    def handle(self, request: BaseModel) -> BaseModel:
        if isinstance(request, ModelLaneCloseoutRequest):
            return ModelLaneCloseoutResult(
                correlation_id=request.correlation_id,
                tree=request.tree,
                verdict=Verdict.OK,
                detail="",
                wip_push="",
                removed=True,
                cell=f"worktree=removed:{request.tree}",
            )
        return ModelLaneTreeInventoryResult(
            correlation_id=cast(
                "ModelLaneTreeInventoryRequest", request
            ).correlation_id,
            trees=tuple(
                ModelLaneTreeLine(
                    path=str(self._lane_dir / f"OMN-{n}" / ("repo" * 8)),
                    repository="r",
                    branch="b",
                    head="h",
                    clean=True,
                    unpushed=0,
                    upstream="",
                )
                for n in range(TREES)
            ),
        )


def test_the_summary_stays_under_4000_characters_with_many_trees(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        module, "_contract_handler", lambda node, _op: _Edge(tmp_path, node)
    )
    result = module.HandlerLaneCloseoutRun().handle(
        ModelLaneCloseoutRunRequest(lane="lane-1", lane_dir=str(tmp_path))
    )
    assert len(result.closeouts) == TREES
    assert len(result.summary) <= SUMMARY_LIMIT
    assert result.summary.startswith("lane closeout: ")
    assert "more trees" in result.summary
