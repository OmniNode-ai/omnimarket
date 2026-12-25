# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain of the seam graph defects node: request in, defect report out.

The request runs through the declarative node over a one-contract checkout,
with the rule read from the example overlay.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.models.model_seam_graph_defects import (
    EnumSeamDefectClass,
    ModelSeamGraphRequest,
    ModelSeamGraphRule,
)
from omnimarket.nodes.node_seam_graph_defects_compute import (
    NodeSeamGraphDefectsCompute,
)
from omnimarket.nodes.node_seam_graph_defects_compute.handlers.handler_seam_graph_defects import (
    HandlerSeamGraphDefects,
)

pytestmark = pytest.mark.unit

TOPIC = "onex.evt.a.made.v1"


def _example_rule() -> ModelSeamGraphRule:
    path = NodeSeamGraphDefectsCompute.contract_path.with_name("overlay.example.yaml")
    return ModelSeamGraphRule.model_validate(
        yaml.safe_load(path.read_text(encoding="utf-8"))
    )


def test_golden_chain_request_to_report(tmp_path: Path) -> None:
    node_dir = tmp_path / "repo_a" / "src" / "omnimarket" / "nodes" / "node_pub"
    node_dir.mkdir(parents=True)
    (node_dir / "contract.yaml").write_text(
        yaml.safe_dump({"event_bus": {"publish_topics": [TOPIC]}}), encoding="utf-8"
    )
    rule = _example_rule()
    (tmp_path / rule.overlay_repo).mkdir()
    request = ModelSeamGraphRequest(
        rule=rule,
        repo_roots={
            "repo_a": str(tmp_path / "repo_a"),
            rule.overlay_repo: str(tmp_path / rule.overlay_repo),
        },
    )

    report = NodeSeamGraphDefectsCompute().handle(request)

    assert [group.defect_class for group in report.groups] == list(EnumSeamDefectClass)
    unread = next(
        group
        for group in report.groups
        if group.defect_class is EnumSeamDefectClass.TOPIC_PUBLISHED_NO_SUBSCRIBER
    )
    assert [defect.subject for defect in unread.first] == [TOPIC]
    assert report.counts.nodes == 1
    assert report.terminal_failure_cause is None


def test_error_chain_handler_refuses_repo_without_checkout() -> None:
    request = ModelSeamGraphRequest(rule=_example_rule(), repo_roots={})

    with pytest.raises(ValueError, match="repo_a"):
        HandlerSeamGraphDefects().handle(request)


def test_error_chain_handle_terminal_carries_failure_cause() -> None:
    request = ModelSeamGraphRequest(rule=_example_rule(), repo_roots={})

    report = HandlerSeamGraphDefects().handle_terminal(request)

    assert report.terminal_failure_cause is not None
    assert "repo_a" in report.terminal_failure_cause
    assert report.contracts_read == 0
