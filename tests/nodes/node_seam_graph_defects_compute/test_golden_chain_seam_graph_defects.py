# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden-chain edge and error-chain tests for the seam defect derivator (OMN-19998).

The nine-kind golden and failing-control tests are in test_seam_graph_defects.py.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.models.model_seam_graph_defects import (
    EnumSeamDefectClass,
    ModelSeamGraphRequest,
    ModelSeamGraphRule,
    ModelSeamNodeFact,
)
from omnimarket.nodes.node_seam_graph_defects_compute.handlers.handler_seam_graph_defects import (
    HandlerSeamGraphDefects,
    derive_seam_defects,
)
from tests.nodes.node_seam_graph_defects_compute.test_seam_graph_defects import (
    T1,
    T2,
    T_CMD,
    _facts,
    _golden_imports,
    _golden_nodes,
    _group,
    _node,
    _rule,
)

pytestmark = pytest.mark.unit


def test_command_topic_never_flagged_by_topic_classes() -> None:
    facts = _facts(
        (
            _node(subscribe_topics=(T_CMD,)),
            _node(name="node_dispatch", publish_topics=("onex.cmd.t9.v1",)),
        )
    )
    report = derive_seam_defects(facts, _rule())

    assert _group(report, EnumSeamDefectClass.TOPIC_SUBSCRIBED_NO_PUBLISHER).count == 0
    assert _group(report, EnumSeamDefectClass.TOPIC_PUBLISHED_NO_SUBSCRIBER).count == 0


def test_external_declarations_clear_topic_defects() -> None:
    facts = _facts(
        (
            _node(subscribe_topics=(T1,), external_produced_topics=(T1,)),
            _node(publish_topics=(T2,), external_consumed_topics=(T2,)),
        )
    )
    report = derive_seam_defects(facts, _rule())

    assert _group(report, EnumSeamDefectClass.TOPIC_SUBSCRIBED_NO_PUBLISHER).count == 0
    assert _group(report, EnumSeamDefectClass.TOPIC_PUBLISHED_NO_SUBSCRIBER).count == 0


def test_overlay_detail_first_n_bounds_the_detail() -> None:
    facts = _facts(
        tuple(_node(name=f"node_s{i}", subscribe_topics=(T1,)) for i in range(1, 4))
    )
    group = _group(
        derive_seam_defects(facts, _rule(detail_first_n=1)),
        EnumSeamDefectClass.TOPIC_SUBSCRIBED_NO_PUBLISHER,
    )

    assert group.first[0].detail == "subscribed by 3: repo_a:node_s1"


def test_first_n_truncates_and_count_is_total() -> None:
    nodes = tuple(
        _node(name=f"node_h{i}", sync_io_hits=(f"src/h{i}.py: open\\(",))
        for i in range(1, 6)
    )
    report = derive_seam_defects(_facts(nodes), _rule())
    group = _group(report, EnumSeamDefectClass.SYNC_IO_HANDLER)

    assert group.count == 5
    assert len(group.first) == 2
    assert [d.subject for d in group.first] == ["node_h1", "node_h2"]


def test_report_is_deterministic_in_input_order() -> None:
    report = derive_seam_defects(_facts(_golden_nodes(), _golden_imports()), _rule())
    reversed_report = derive_seam_defects(
        _facts(tuple(reversed(_golden_nodes())), tuple(reversed(_golden_imports()))),
        _rule(),
    )

    assert reversed_report == report


def test_error_chain_vacuous_graph_refuses() -> None:
    with pytest.raises(ValueError, match="vacuous seam graph"):
        derive_seam_defects(_facts(()), _rule())


def test_error_chain_invalid_command_pattern_refuses() -> None:
    with pytest.raises(ValueError, match="is not a valid regex"):
        derive_seam_defects(_facts((_node(),)), _rule(command_topic_pattern="("))


def test_error_chain_handler_refuses_repo_without_checkout() -> None:
    request = ModelSeamGraphRequest(rule=_rule(), repo_roots={})

    with pytest.raises(ValueError, match="repo_a"):
        HandlerSeamGraphDefects().handle(request)


def test_error_chain_handle_terminal_carries_failure_cause() -> None:
    request = ModelSeamGraphRequest(rule=_rule(), repo_roots={})

    report = HandlerSeamGraphDefects().handle_terminal(request)

    assert report.terminal_failure_cause is not None
    assert "repo_a" in report.terminal_failure_cause
    assert report.contracts_read == 0


def test_error_chain_extra_field_refused() -> None:
    with pytest.raises(ValidationError):
        ModelSeamNodeFact(**_node().model_dump(), surprise=1)


def test_shape_example_overlay_validates() -> None:
    path = (
        Path(__file__).parents[3]
        / "src/omnimarket/nodes/node_seam_graph_defects_compute/overlay.example.yaml"
    )
    rule = ModelSeamGraphRule.model_validate(
        yaml.safe_load(path.read_text(encoding="utf-8"))
    )

    assert rule.overlay_repo == "overlays"
    assert [repo.name for repo in rule.repos] == ["repo_a"]
