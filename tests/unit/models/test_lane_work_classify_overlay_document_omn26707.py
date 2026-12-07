# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane work event classifier's overlay document is a shared model its overlay can be pinned to (OMN-26707).

A node overlay is pinned to a merged revision that already holds its model, so the model lives
in the shared overlay documents package and merges ahead of the node that reads it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    load_structured_overlay,
)
from omnimarket.models.overlay_documents.model_lane_work_classify_overlay import (
    ModelLaneWorkClassifyOverlay,
)

_RULE: dict[str, Any] = {
    "pattern": "non-fast-forward",
    "event": "head_moved",
    "ignore_case": True,
}
_DOC: dict[str, Any] = {
    "schema_version": "lane_work_classify.v1",
    "evidence_limit": 4000,
    "log_timestamp_pattern": r"^\d{4}-\d{2}-\d{2}T[\d:.]+Z ",
    "ci_verdict_events": {"green": "check_green", "red": "check_red"},
    "rules": [
        _RULE,
        {
            "pattern": "lane cell",
            "event": "push_refused",
            "event_class": "guard_ledger_cell",
            "ignore_case": True,
        },
        {
            "pattern": "fails on dev itself",
            "event": "log_read",
            "ignore_case": True,
            "red_kind_check_name": "worker-log-read",
        },
        {
            "pattern": "ruff format",
            "event": "log_read",
            "ignore_case": False,
            "red_kind": "format",
            "source": "ci_job_log",
        },
    ],
}


def _with_rule(**changes: Any) -> dict[str, Any]:
    return {**_DOC, "rules": [{**_RULE, **changes}]}


def test_the_complete_document_loads_and_keeps_rule_order() -> None:
    doc = ModelLaneWorkClassifyOverlay.model_validate(_DOC)

    assert [r.event.value for r in doc.rules] == [
        "head_moved",
        "push_refused",
        "log_read",
        "log_read",
    ]
    assert doc.rules[1].event_class == "guard_ledger_cell"
    assert doc.ci_verdict_events["red"].value == "check_red"


def test_a_document_without_rules_is_refused() -> None:
    with pytest.raises(ValidationError):
        ModelLaneWorkClassifyOverlay.model_validate({**_DOC, "rules": []})


def test_an_unknown_schema_version_is_refused() -> None:
    with pytest.raises(ValidationError):
        ModelLaneWorkClassifyOverlay.model_validate(
            {**_DOC, "schema_version": "lane_work_classify.v0"}
        )


def test_an_unknown_key_is_refused() -> None:
    with pytest.raises(ValidationError):
        ModelLaneWorkClassifyOverlay.model_validate({**_DOC, "extra_key": 1})


def test_a_pattern_that_is_not_a_regular_expression_is_refused() -> None:
    with pytest.raises(ValidationError, match="not a compilable"):
        ModelLaneWorkClassifyOverlay.model_validate(_with_rule(pattern="("))


def test_an_event_a_worker_text_cannot_name_is_refused() -> None:
    with pytest.raises(ValidationError, match="cannot be named from worker text"):
        ModelLaneWorkClassifyOverlay.model_validate(_with_rule(event="check_green"))


def test_an_event_class_the_event_does_not_carry_is_refused() -> None:
    with pytest.raises(ValidationError):
        ModelLaneWorkClassifyOverlay.model_validate(
            _with_rule(event="head_moved", event_class="hook")
        )


def test_a_red_kind_check_name_on_another_event_is_refused() -> None:
    with pytest.raises(ValidationError, match="belongs to a log_read rule"):
        ModelLaneWorkClassifyOverlay.model_validate(_with_rule(red_kind_check_name="x"))


def test_a_verdict_word_mapped_to_a_non_check_event_is_refused() -> None:
    with pytest.raises(ValidationError, match="only to check events"):
        ModelLaneWorkClassifyOverlay.model_validate(
            {**_DOC, "ci_verdict_events": {"green": "pushed"}}
        )


def test_the_model_is_frozen() -> None:
    doc = ModelLaneWorkClassifyOverlay.model_validate(_DOC)

    with pytest.raises(ValidationError):
        doc.__setattr__("rules", ())


def test_the_evidence_limit_and_the_log_timestamp_pattern_load() -> None:
    doc = ModelLaneWorkClassifyOverlay.model_validate(_DOC)

    assert doc.evidence_limit == 4000
    assert doc.log_timestamp_pattern is not None


def test_a_document_without_an_evidence_limit_is_refused() -> None:
    bare = {k: v for k, v in _DOC.items() if k != "evidence_limit"}

    with pytest.raises(ValidationError):
        ModelLaneWorkClassifyOverlay.model_validate(bare)


def test_an_evidence_limit_below_one_is_refused() -> None:
    with pytest.raises(ValidationError):
        ModelLaneWorkClassifyOverlay.model_validate({**_DOC, "evidence_limit": 0})


def test_a_log_timestamp_pattern_that_is_not_a_regular_expression_is_refused() -> None:
    with pytest.raises(ValidationError, match="not a compilable"):
        ModelLaneWorkClassifyOverlay.model_validate(
            {**_DOC, "log_timestamp_pattern": "("}
        )


def test_a_rule_names_its_red_kind_and_source() -> None:
    doc = ModelLaneWorkClassifyOverlay.model_validate(_DOC)

    assert doc.rules[3].red_kind == "format"
    assert doc.rules[3].source == "ci_job_log"
    assert doc.rules[0].red_kind is None
    assert doc.rules[0].source is None


def test_a_red_kind_on_another_event_is_refused() -> None:
    with pytest.raises(ValidationError, match="red_kind belongs to a log_read rule"):
        ModelLaneWorkClassifyOverlay.model_validate(_with_rule(red_kind="format"))


def test_a_red_kind_beside_a_red_kind_check_name_is_refused() -> None:
    with pytest.raises(ValidationError, match="not both"):
        ModelLaneWorkClassifyOverlay.model_validate(
            _with_rule(
                event="log_read",
                red_kind="format",
                red_kind_check_name="x",
            )
        )


def test_an_unknown_source_is_refused() -> None:
    with pytest.raises(ValidationError):
        ModelLaneWorkClassifyOverlay.model_validate(_with_rule(source="stdout"))


def _load_structured_overlay(
    root: Path, document: dict[str, Any]
) -> ModelLaneWorkClassifyOverlay:
    overlay_id = "node_lane_work_event_classify_compute"
    path = root / overlay_id / "overlay.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return load_structured_overlay(
        overlay_id,
        ModelLaneWorkClassifyOverlay,
        {"ONEX_SKILL_OVERLAY_ROOTS": str(root)},
    )


def test_structured_overlay_loads_known_good(tmp_path: Path) -> None:
    overlay = _load_structured_overlay(tmp_path, _DOC)

    assert [rule.pattern for rule in overlay.rules] == [
        rule["pattern"] for rule in _DOC["rules"]
    ]
    assert overlay.evidence_limit == _DOC["evidence_limit"]


def test_structured_overlay_refuses_bad_evidence_limit(tmp_path: Path) -> None:
    with pytest.raises(NodeOverlayError, match="evidence_limit"):
        _load_structured_overlay(tmp_path, {**_DOC, "evidence_limit": 0})
