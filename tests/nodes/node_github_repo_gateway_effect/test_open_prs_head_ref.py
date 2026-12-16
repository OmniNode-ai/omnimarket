# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""open_prs_list answers carry the head branch (the lane relay reads it)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.handlers.scm.handler_scm_local_state import HandlerScmLocalState
from omnimarket.models.model_github_gateway_io import ModelOpenPrSummary
from omnimarket.models.scm.model_scm_command import (
    EnumScmLocalRead,
    ModelScmLocalReadRequest,
)
from omnimarket.nodes.node_github_repo_gateway_effect.read_operations import (
    read_open_prs_list,
)

_REPO = "OmniNode-ai/omnimarket"
_HEAD_REF = "omn-27177-head-ref"

# The keys a consumer of the PR list reads from either answer.
_RELAY_KEYS = {"number", "title", "head_ref"}


class _Transport:
    def fetch_open_pr_summaries(self, repo: str) -> list[dict[str, Any]]:
        return [
            {
                "number": 77,
                "title": "feat(OMN-27177): x",
                "isDraft": False,
                "mergeStateStatus": "CLEAN",
                "reviewDecision": None,
                "headRefName": _HEAD_REF,
            }
        ]


def _watcher_answer(tmp_path: Path) -> dict[str, Any]:
    tick = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    state = {
        "schema": 1,
        "last_tick": tick,
        "prs": {
            "omnimarket#77": {
                "cls": "pending",
                "facts": {
                    "number": 77,
                    "node_id": "PR_x",
                    "title": "feat(OMN-27177): x",
                    "state": "OPEN",
                    "draft": False,
                    "head_ref": _HEAD_REF,
                    "head_sha": "a" * 40,
                },
            }
        },
    }
    path = tmp_path / "state.json"
    path.write_text(json.dumps(state), encoding="utf-8")
    result = HandlerScmLocalState().handle(
        ModelScmLocalReadRequest(
            read=EnumScmLocalRead.PR_LIST, repo=_REPO, watcher_state_path=str(path)
        )
    )
    assert result.answered, result
    answer: dict[str, Any] = json.loads(json.dumps(result.result))
    return answer


def _bus_answer() -> dict[str, Any]:
    return read_open_prs_list(_Transport(), _REPO).model_dump(mode="json")


def test_open_pr_summary_head_ref_is_required() -> None:
    with pytest.raises(ValidationError, match="head_ref"):
        ModelOpenPrSummary.model_validate(
            {
                "number": 1,
                "title": "t",
                "is_draft": False,
                "merge_state_status": "CLEAN",
            }
        )


def test_open_pr_summary_head_ref_is_filled_from_head_ref_name() -> None:
    pr = read_open_prs_list(_Transport(), _REPO).prs[0]
    assert pr.head_ref == _HEAD_REF


def test_open_prs_bus_watcher_same_keys(tmp_path: Path) -> None:
    bus_pr = _bus_answer()["prs"][0]
    watcher_pr = _watcher_answer(tmp_path)["prs"][0]
    assert set(bus_pr) >= _RELAY_KEYS
    assert set(watcher_pr) >= _RELAY_KEYS
    for key in _RELAY_KEYS:
        assert bus_pr[key] == watcher_pr[key]


def test_open_heads_reader_does_not_raise_on_a_bus_answer() -> None:
    answer = _bus_answer()
    heads = {pr["number"]: pr["head_ref"] for pr in answer["prs"]}
    assert heads == {77: _HEAD_REF}
