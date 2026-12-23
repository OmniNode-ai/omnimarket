# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Hand-calculated oracles for the record-summary evaluation harness (OMN-27667)."""

from __future__ import annotations

import ast
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import jsonschema
import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_record_summary_eval_orchestrator.handlers.handler_record_summary_eval import (
    HandlerRecordSummaryEval,
)
from omnimarket.nodes.node_record_summary_eval_orchestrator.handlers.savings import (
    ReaderCountsMissingError,
    build_savings_sentence,
)
from omnimarket.nodes.node_record_summary_eval_orchestrator.models.model_record_summary_eval_request import (
    ModelRecordSummaryEvalRequest,
)
from omnimarket.nodes.node_record_summary_eval_orchestrator.models.model_record_summary_eval_result import (
    ModelEvalReport,
    ModelRecordSummaryEvalResult,
)

pytestmark = pytest.mark.unit
FROZEN = datetime(2026, 12, 1, tzinfo=UTC)
FIXTURE = Path(__file__).parent / "fixtures" / "dry_run_30x3.json"


def _rec(name: str, cluster: str | None = None) -> dict[str, Any]:
    return {
        "record_sha256": name,
        "kind": "ledger",
        "cluster_id": cluster or f"c-{name}",
    }


def _arm(arm_id: str, **extra: Any) -> dict[str, Any]:
    return {"arm_id": arm_id, **extra}


def _cell(rec: str, arm: str, ok: bool, **extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "record_sha256": rec,
        "arm_id": arm,
        "source_sha256": rec,
        "position": 0,
        "raw_strict_pass": ok,
        "accepted": ok,
        "shipped": ok,
        "input_tokens": 100,
        "output_tokens": 10,
    }
    return base | extra


def _request(
    test_records: list[dict[str, Any]],
    outcomes: dict[str, list[bool]],
    *,
    plan: dict[str, Any] | None = None,
    **manifest: Any,
) -> dict[str, Any]:
    arms = [
        _arm(a, is_incumbent=i == 0, is_candidate=i > 0) for i, a in enumerate(outcomes)
    ]
    cells = [
        _cell(r["record_sha256"], a, ok)
        for a, oks in outcomes.items()
        for r, ok in zip(test_records, oks, strict=True)
    ]
    kind_plan = {"kind": "ledger", "required_size": 1, "available_count": 1000}
    return {
        "correlation_id": str(UUID(int=1)),
        "mode": "confirmatory",
        "first_test_call_at": "2026-12-02T00:00:00Z",
        "manifest": {
            "frozen_at": FROZEN.isoformat(),
            "development_records": [_rec("dev-1"), _rec("dev-2")],
            "test_records": test_records,
            "arms": arms,
            "kind_plans": [kind_plan | (plan or {})],
            **manifest,
        },
        "cells": cells,
    }


def _run(raw: dict[str, Any]) -> ModelRecordSummaryEvalResult:
    return HandlerRecordSummaryEval().handle(
        ModelRecordSummaryEvalRequest.model_validate(raw)
    )


def _twelve() -> dict[str, Any]:
    """Incumbent passes 6 of 12; A passes those and 3 more; B swaps 2 wins for 2 losses."""
    records = [_rec(f"r{i:02d}") for i in range(12)]
    inc = [True] * 6 + [False] * 6
    a = [True] * 9 + [False] * 3
    b = [False] * 2 + [True] * 6 + [False] * 4
    return _request(records, {"inc": inc, "a": a, "b": b})


# ---- AC1 -------------------------------------------------------------------


def test_ac1_twelve_record_fixture_matches_hand_numbers() -> None:
    result = _run(_twelve())
    assert result.status == "completed", result.refusals
    assert result.report is not None
    kind = result.report.kinds[0]
    arms = {x.arm_id: x for x in kind.arms}
    assert [arms[n].shipped.count for n in ("inc", "a", "b")] == [6, 9, 6]
    assert {arms[n].shipped.n for n in arms} == {12}
    # Wilson 95 percent for 9 of 12, computed by hand.
    assert arms["a"].shipped.wilson_low == pytest.approx(0.4677, abs=1e-3)
    assert arms["a"].shipped.wilson_high == pytest.approx(0.9111, abs=1e-3)
    diffs = {d.arm_id: d for d in kind.differences}
    # a - inc: 3 wins, 0 losses. The resampled sum is Binomial(12, 1/4):
    # CDF 0:.0317 1:.1584 ... 5:.9456 6:.9857, so 2.5% -> 0, 97.5% -> 6/12.
    assert (diffs["a"].wins, diffs["a"].losses, diffs["a"].pairs) == (3, 0, 12)
    assert diffs["a"].estimate == pytest.approx(0.25)
    assert diffs["a"].two_sided_low == pytest.approx(0.0)
    assert diffs["a"].two_sided_high == pytest.approx(0.5)
    # Two candidates: one-sided 0.05 / 2 = 0.025, CDF(0)=.0317 >= .025 -> 0.
    assert diffs["a"].adjusted_alpha == pytest.approx(0.025)
    assert diffs["a"].adjusted_one_sided_low == pytest.approx(0.0)
    assert diffs["a"].non_inferior is True
    assert (diffs["b"].wins, diffs["b"].losses) == (2, 2)
    assert diffs["b"].estimate == pytest.approx(0.0)
    assert diffs["b"].non_inferior is False


def test_ac1_unequal_clusters_weighted_estimate() -> None:
    # Cluster X holds 3 records (all wins), Y 1 record (loss), weight 2 on Y.
    # Weighted: (1 + 1 + 1 - 2) / (1 + 1 + 1 + 2) = 1/5.
    records = [_rec("x1", "X"), _rec("x2", "X"), _rec("x3", "X"), _rec("y1", "Y")]
    records[3]["weight"] = 2
    result = _run(
        _request(records, {"inc": [False] * 3 + [True], "a": [True] * 3 + [False]})
    )
    assert result.report is not None, result.refusals
    diff = result.report.kinds[0].differences[0]
    assert (diff.pairs, diff.clusters, diff.wins, diff.losses) == (4, 2, 3, 1)
    assert diff.estimate == pytest.approx(0.2)
    # Two clusters resampled: {X,X}=+1 (1/4), {X,Y}=+0.2 (1/2), {Y,Y}=-1 (1/4).
    assert diff.two_sided_low == pytest.approx(-1.0)
    assert diff.two_sided_high == pytest.approx(1.0)


def test_ac1_decision_follows_adjusted_bound_not_two_sided() -> None:
    # 4 wins of 100: P(no win resampled) = .96**100 = .01687, between .05/3 and .025.
    records = [_rec(f"r{i:03d}") for i in range(100)]
    wins = [True] * 4 + [False] * 96
    none = [False] * 100
    result = _run(_request(records, {"inc": none, "a": wins, "b": none, "c": none}))
    assert result.report is not None, result.refusals
    diff = result.report.kinds[0].differences[0]
    assert diff.two_sided_low > 0.0
    assert diff.adjusted_one_sided_low == pytest.approx(0.0)


# ---- AC2 -------------------------------------------------------------------


def test_ac2_development_hash_in_test_set_is_refused_by_name() -> None:
    raw = _twelve()
    raw["manifest"]["test_records"].append(_rec("dev-1", "c-other"))
    result = _run(raw)
    assert result.status == "refused"
    assert result.report is None
    assert any("development record dev-1" in r for r in result.refusals)


def test_ac2_development_cluster_in_test_set_is_refused() -> None:
    raw = _twelve()
    raw["manifest"]["test_records"][0]["cluster_id"] = "c-dev-2"
    result = _run(raw)
    assert result.status == "refused"
    assert any(
        "record r00 shares development cluster c-dev-2" in r for r in result.refusals
    )


def test_ac2_late_freeze_is_refused() -> None:
    raw = _twelve()
    raw["first_test_call_at"] = "2026-11-30T00:00:00Z"
    assert _run(raw).status == "refused"


@pytest.mark.parametrize(
    ("mutate", "needle"),
    [
        (lambda r: r["cells"].pop(0), "missing cell"),
        (lambda r: r["cells"].append(dict(r["cells"][0])), "duplicate cell"),
        (
            lambda r: r["manifest"].update(
                exclusions=[{"arm_id": "b", "kind": "ledger", "reason": "D3"}]
            ),
            "excluded or unknown cell",
        ),
        (lambda r: r["cells"][0].update(source_sha256="other"), "source hash"),
        (lambda r: r["cells"][0].update(attempts=2), "attempts"),
    ],
)
def test_ac2_execution_matrix_must_be_complete(mutate: Any, needle: str) -> None:
    raw = _twelve()
    mutate(raw)
    result = _run(raw)
    assert result.status == "refused"
    assert any(needle in r for r in result.refusals), result.refusals


def test_ac2_stated_exclusion_is_not_a_missing_cell() -> None:
    raw = _twelve()
    raw["manifest"]["exclusions"] = [{"arm_id": "b", "kind": "ledger", "reason": "D3"}]
    raw["cells"] = [c for c in raw["cells"] if c["arm_id"] != "b"]
    result = _run(raw)
    assert result.status == "completed", result.refusals
    assert result.report is not None
    assert [e.reason for e in result.report.exclusions] == ["D3"]


# ---- AC3 -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("required", "available"),
    [(600, 1000), (300, 250)],
)
def test_ac3_short_sample_is_inconclusive(required: int, available: int) -> None:
    raw = _twelve()
    raw["manifest"]["kind_plans"][0].update(
        required_size=required, available_count=available
    )
    result = _run(raw)
    assert result.report is not None
    assert result.markdown is not None
    kind = result.report.kinds[0]
    assert kind.verdict == "inconclusive"
    size = kind.sample_size
    assert (size.required, size.cap, size.available) == (required, 400, available)
    assert f"required {required}, cap 400, available {available}" in result.markdown


def _backends(n: int) -> list[dict[str, Any]]:
    return [
        {"backend_id": f"zz-{i}", "destination_class": "lab", "healthy": True}
        for i in range(n)
    ]


@pytest.mark.parametrize(
    ("d3", "count", "ranked"), [(False, 2, False), (True, 1, False), (True, 2, True)]
)
def test_ac3_routable_set_decides_ranking(d3: bool, count: int, ranked: bool) -> None:
    raw = _twelve()
    raw["manifest"]["d3_answered"] = d3
    raw["manifest"]["kind_plans"][0]["routable_backends"] = _backends(count)
    for i, arm in enumerate(raw["manifest"]["arms"][:2]):
        arm["backend_id"] = f"zz-{i}"
    result = _run(raw)
    assert result.report is not None
    assert result.markdown is not None
    ranking = result.report.kinds[0].ranking
    literal = "model ranking not run: one routable model"
    assert (ranking.status == "ranked") is ranked
    assert (literal in result.markdown) is not ranked
    assert bool(ranking.arm_ids) is ranked


# ---- AC4 -------------------------------------------------------------------


def _labelled() -> dict[str, Any]:
    raw = _twelve()
    # Every cell passes the extractor for arm a on r00..r08; the reader marks 2 wrong.
    raw["hand_labels"] = {
        "label_file_id": "labels-1",
        "labels": [
            {"record_sha256": f"r{i:02d}", "arm_id": "a", "critical_error": i < 2}
            for i in range(12)
        ],
    }
    return raw


def test_ac4_three_columns_and_false_accept_from_labels() -> None:
    raw = _labelled()
    for cell in raw["cells"]:
        if cell["arm_id"] == "a" and cell["record_sha256"] == "r09":
            cell["raw_strict_pass"] = True
        if cell["arm_id"] == "a" and cell["record_sha256"] == "r08":
            cell.update(accepted=True, shipped=False)
    result = _run(raw)
    assert result.report is not None, result.refusals
    a = next(x for x in result.report.kinds[0].arms if x.arm_id == "a")
    assert (a.raw_strict_pass.count, a.accept_rate.count, a.shipped.count) == (10, 9, 8)
    # Every shipped record passed the extractor, so an extractor count would be 0.
    fa = a.false_accept
    assert (fa.source, fa.label_file_id) == ("hand_labels", "labels-1")
    assert (fa.numerator, fa.denominator) == (2, 8)


@pytest.mark.parametrize(
    "path",
    [
        "raw_strict_pass",
        "accept_rate",
        "shipped",
        "false_accept",
        "false_accept.source",
    ],
)
def test_ac4_json_schema_requires_columns(path: str) -> None:
    result = _run(_labelled())
    assert result.report is not None
    schema = ModelEvalReport.model_json_schema()
    data = json.loads(result.report.model_dump_json())
    jsonschema.validate(data, schema)
    target = data["kinds"][0]["arms"][0]
    *parents, leaf = path.split(".")
    for part in parents:
        target = target[part]
    del target[leaf]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(data, schema)


def test_ac4_extractor_sourced_false_accept_fails() -> None:
    result = _run(_labelled())
    assert result.report is not None
    data = json.loads(result.report.model_dump_json())
    data["kinds"][0]["arms"][0]["false_accept"]["source"] = "extractor"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(data, ModelEvalReport.model_json_schema())
    with pytest.raises(ValidationError):
        ModelEvalReport.model_validate(data)


# ---- AC5 -------------------------------------------------------------------


def test_ac5_missing_cache_read_prints_not_measured() -> None:
    result = _run(_twelve())
    assert result.report is not None
    assert result.markdown is not None
    arm = result.report.kinds[0].arms[0]
    assert arm.cache_read_tokens == "not measured"
    assert arm.input_tokens == 1200
    assert "not measured" in result.markdown


def test_ac5_no_savings_sentence_without_counts() -> None:
    with pytest.raises(ReaderCountsMissingError) as caught:
        build_savings_sentence(None)
    message = str(caught.value).lower()
    assert "saving" not in message
    assert "saves" not in message
    result = _run(_twelve())
    assert result.report is not None
    assert result.markdown is not None
    assert result.report.savings_sentence is None
    assert "saving" not in result.markdown
    assert "saves" not in result.markdown


def test_ac5_savings_sentence_renders_counts() -> None:
    raw = _twelve()
    raw["savings_counts"] = {
        "summarized_records": 10,
        "source_tokens": 14440,
        "summary_tokens": 3000,
    }
    result = _run(raw)
    assert result.markdown is not None
    assert "saves 11440 reader tokens over 10 summarized records" in result.markdown


# ---- AC6 (offline half: the fixture the lab dry run feeds the node) ----------


def test_ac6_dry_run_fixture_prints_table_drift_and_noise() -> None:
    raw = json.loads(FIXTURE.read_text())
    assert len(raw["manifest"]["development_records"]) == 30
    assert len(raw["manifest"]["arms"]) == 3
    result = _run(raw)
    assert result.status == "completed", result.refusals
    assert result.report is not None
    assert result.markdown is not None
    jsonschema.validate(
        json.loads(result.report.model_dump_json()), ModelEvalReport.model_json_schema()
    )
    assert "| arm | raw strict pass | accept rate | shipped |" in result.markdown
    assert result.report.drift_line in result.markdown
    assert result.report.noise_line in result.markdown
    assert [x.cells for x in result.report.kinds[0].arms] == [30, 30, 30]


def test_estimator_module_does_no_io() -> None:
    import omnimarket.nodes.node_record_summary_eval_orchestrator.handlers.estimator as mod

    tree = ast.parse(Path(mod.__file__).read_text())
    names = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in node.names
    }
    assert not names & {"subprocess", "socket", "requests", "os"}
