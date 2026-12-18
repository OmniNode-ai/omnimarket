# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A change aimed at a frozen repository is finished there or ported to omnimarket."""

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_frozen_repo_change_verdict_compute import (
    HandlerFrozenRepoChangeVerdict,
)
from omnimarket.nodes.node_frozen_repo_change_verdict_compute.models.model_frozen_repo_change_verdict import (
    EnumChangeVerdict,
    ModelChangedFile,
    ModelFrozenRepoChangeRequest,
)

pytestmark = pytest.mark.unit

RULING = "2026-12-15T12:09:12Z"


def verdict(files, *, pr_open=False, opened_at=None):
    request = ModelFrozenRepoChangeRequest(
        ruling_time=RULING,
        pull_request_open=pr_open,
        opened_at=opened_at,
        files=tuple(files),
    )
    return HandlerFrozenRepoChangeVerdict().handle(request)


def test_the_stranded_branch_is_port():
    result = verdict(
        [
            ModelChangedFile(
                path="contracts/OMN-17009.yaml", status="added", added=21, deleted=0
            ),
            ModelChangedFile(
                path="scripts/tick.py", status="modified", added=11, deleted=5
            ),
            ModelChangedFile(
                path="tests/test_a.py", status="modified", added=1, deleted=0
            ),
            ModelChangedFile(
                path="tests/test_b.py", status="modified", added=34, deleted=0
            ),
        ]
    )
    assert result.verdict is EnumChangeVerdict.MOVE_TO_MARKET
    text = " ".join(result.reasons)
    assert "contracts/OMN-17009.yaml" in text
    assert "+67/-5" in text
    assert "port it to omnimarket as a node and delete the frozen copy" in text


def test_a_pull_request_opened_before_the_ruling_is_finish_even_when_additive():
    result = verdict(
        [ModelChangedFile(path="new.py", status="added", added=50, deleted=0)],
        pr_open=True,
        opened_at="2026-12-15T11:00:00Z",
    )
    assert result.verdict is EnumChangeVerdict.FINISH


def test_a_pull_request_opened_after_the_ruling_is_judged_by_its_lines():
    result = verdict(
        [ModelChangedFile(path="new.py", status="added", added=5, deleted=0)],
        pr_open=True,
        opened_at="2026-12-15T12:30:00Z",
    )
    assert result.verdict is EnumChangeVerdict.MOVE_TO_MARKET


def test_an_in_place_edit_with_added_not_above_deleted_is_finish():
    result = verdict(
        [ModelChangedFile(path="a.py", status="modified", added=4, deleted=9)]
    )
    assert result.verdict is EnumChangeVerdict.FINISH


def test_equal_counts_are_finish():
    result = verdict(
        [ModelChangedFile(path="a.py", status="modified", added=4, deleted=4)]
    )
    assert result.verdict is EnumChangeVerdict.FINISH


def test_a_deletion_only_change_is_finish():
    result = verdict(
        [ModelChangedFile(path="old.py", status="deleted", added=0, deleted=80)]
    )
    assert result.verdict is EnumChangeVerdict.FINISH


def test_net_added_lines_without_a_new_file_is_port_naming_the_counts():
    result = verdict(
        [ModelChangedFile(path="a.py", status="modified", added=10, deleted=2)]
    )
    assert result.verdict is EnumChangeVerdict.MOVE_TO_MARKET
    assert "+10/-2" in " ".join(result.reasons)


def test_a_rename_is_not_an_added_file():
    result = verdict(
        [ModelChangedFile(path="b.py", status="renamed", added=0, deleted=0)]
    )
    assert result.verdict is EnumChangeVerdict.FINISH


def test_the_contract_publishes_the_completed_event_on_its_declared_topic():
    contract_path = (
        Path(__file__).resolve().parents[3]
        / "src/omnimarket/nodes/node_frozen_repo_change_verdict_compute/contract.yaml"
    )
    contract = yaml.safe_load(contract_path.read_text())
    assert (
        "onex.evt.omnimarket.frozen-repo-change-verdict-completed.v1"
        in contract["event_bus"]["publish_topics"]
    )
