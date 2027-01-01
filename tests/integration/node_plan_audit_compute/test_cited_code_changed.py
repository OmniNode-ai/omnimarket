# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A plan whose cited code changed or disappeared is flagged (OMN-16197 AC1).

The graph facts are the records the pinned graph release wrote for two commits of
a small repository (``tests/fixtures/enola_graph``). Between them
``Price.total``, ``HandlerPrice.handle`` and ``Rate.__init__`` changed, with the
classes that hold them. The audit takes both record
sets as input data and reads no repository and no clock.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_plan_audit_compute.handlers.handler_plan_audit_compute import (
    HandlerPlanAuditCompute,
)
from omnimarket.nodes.node_plan_audit_compute.models.model_plan_audit_compute_request import (
    ModelPlanAuditComputeRequest,
)
from omnimarket.nodes.node_plan_audit_compute.models.model_plan_audit_compute_result import (
    ModelPlanAuditComputeResult,
)

pytestmark = pytest.mark.integration

_FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "enola_graph"
_RECEIPT = "src/shop/bill.receipt"
_BILL = "src/shop/bill.bill"


def _facts(side: str) -> list[dict[str, Any]]:
    text = (_FIXTURES / f"{side}.facts.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _edit(
    facts: list[dict[str, Any]], name: str, **changes: Any
) -> list[dict[str, Any]]:
    assert any(fact["name"] == name for fact in facts), name
    return [{**fact, **changes} if fact["name"] == name else fact for fact in facts]


def _without(facts: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    assert any(fact["name"] == name for fact in facts), name
    return [fact for fact in facts if fact["name"] != name]


def _audit(
    tmp_path: Path, cited: str, tip: list[dict[str, Any]] | None = None
) -> ModelPlanAuditComputeResult:
    plan = tmp_path / "plan.md"
    plan.write_text(
        "# Plan\n\nOMN-16197\n\nverified: 2026-12-24 via a reading\n\n" + cited + "\n",
        encoding="utf-8",
    )
    request = ModelPlanAuditComputeRequest.model_validate(
        {
            "plan_path": str(plan),
            "code_facts": {
                "read_commit": _facts("base"),
                "tip": _facts("head") if tip is None else tip,
            },
        }
    )
    return HandlerPlanAuditCompute().handle(request)


def _places(result: ModelPlanAuditComputeResult) -> list[tuple[str, str, str]]:
    return [(p.citation, p.status, p.symbol) for p in result.plans[0].cited_code]


@pytest.mark.parametrize(
    "citation",
    [
        "src/shop/prices.py:3",
        "src/shop/prices.py::Price.total",
        "src/shop/prices.py:2-3",
        "prices.py#L3",
    ],
)
def test_a_cited_symbol_that_changed_fails_the_plan(
    tmp_path: Path, citation: str
) -> None:
    result = _audit(tmp_path, f"The sum is at {citation} today.")

    assert result.verdict == "FAIL"
    assert result.passed is False
    assert _places(result) == [(citation, "changed", "src/shop/prices.Price.total")]
    assert any("src/shop/prices.Price.total" in item for item in result.violations)


def test_a_repo_and_ref_prefix_does_not_hide_the_path(tmp_path: Path) -> None:
    result = _audit(tmp_path, "Fix site: shop@dev:src/shop/prices.py:3")

    assert _places(result) == [
        ("src/shop/prices.py:3", "changed", "src/shop/prices.Price.total")
    ]


def test_a_backticked_symbol_name_is_a_citation(tmp_path: Path) -> None:
    result = _audit(tmp_path, "Call `Price.total()` from the writer.")

    assert _places(result) == [
        ("Price.total", "changed", "src/shop/prices.Price.total")
    ]


def test_a_cited_symbol_that_is_gone_fails_the_plan(tmp_path: Path) -> None:
    result = _audit(
        tmp_path,
        "See src/shop/bill.py::receipt.",
        tip=_without(_facts("head"), _RECEIPT),
    )

    assert result.verdict == "FAIL"
    assert _places(result) == [("src/shop/bill.py::receipt", "gone", _RECEIPT)]


def test_a_change_elsewhere_in_the_cited_file_is_not_flagged(tmp_path: Path) -> None:
    """A file comparison would flag this; the cited symbol did not change."""
    tip = _edit(_facts("head"), _BILL, props={"body_hash": "0" * 16})

    result = _audit(tmp_path, "See src/shop/bill.py:12.", tip=tip)

    assert result.verdict == "PASS"
    assert _places(result) == [("src/shop/bill.py:12", "unchanged", _RECEIPT)]


def test_a_symbol_that_only_moved_is_unchanged(tmp_path: Path) -> None:
    tip = _edit(_facts("head"), _RECEIPT, line=40, end_line=41)

    result = _audit(tmp_path, "See src/shop/bill.py:12.", tip=tip)

    assert result.verdict == "PASS"
    assert _places(result) == [("src/shop/bill.py:12", "unchanged", _RECEIPT)]


@pytest.mark.parametrize(
    "citation",
    [
        "src/shop/prices.py:99",
        "src/shop/absent.py:1",
        "src/shop/bill.py",
        "src/shop/bill.py::nothing_here",
        "src/shop/nodes/node_price_effect/contract.yaml:3",
    ],
)
def test_a_place_with_no_symbol_is_listed_as_unknown(
    tmp_path: Path, citation: str
) -> None:
    result = _audit(tmp_path, f"See {citation}.")

    assert _places(result) == [(citation, "unknown", "")]
    assert result.plans[0].cited_code[0].reason
    assert result.verdict == "WARN"
    assert result.passed is True
    assert any(citation in item for item in result.warnings)


def test_a_name_that_fits_several_symbols_is_unknown(tmp_path: Path) -> None:
    result = _audit(tmp_path, "The `handle` method does it.")

    assert _places(result) == [("handle", "unknown", "")]


def test_a_symbol_without_a_body_hash_is_unknown_not_unchanged(tmp_path: Path) -> None:
    tip = _edit(_facts("head"), _RECEIPT, props={})

    result = _audit(tmp_path, "See src/shop/bill.py:12.", tip=tip)

    assert _places(result) == [("src/shop/bill.py:12", "unknown", "")]


def test_links_documents_and_plain_words_are_not_cited_places(tmp_path: Path) -> None:
    result = _audit(
        tmp_path,
        "Read https://example.com/src/shop/prices.py and notes.md, then `verified`.",
    )

    assert _places(result) == []
    assert result.verdict == "PASS"


def test_without_code_facts_the_audit_is_as_before(tmp_path: Path) -> None:
    plan = tmp_path / "plan.md"
    plan.write_text(
        "# Plan\n\nOMN-16197\n\nverified: 2026-12-24 via a reading\n\n"
        "src/shop/prices.py:3\n",
        encoding="utf-8",
    )

    result = HandlerPlanAuditCompute().handle(
        ModelPlanAuditComputeRequest(plan_path=str(plan))
    )

    assert result.verdict == "PASS"
    assert result.plans[0].cited_code == []
    assert "cited_code" not in [check.name for check in result.plans[0].checks]


def test_facts_with_no_symbol_are_refused_not_read_as_all_gone(
    tmp_path: Path,
) -> None:
    no_symbols = [fact for fact in _facts("head") if fact["kind"] != "symbol"]

    with pytest.raises(ValidationError):
        _audit(tmp_path, "See src/shop/bill.py:12.", tip=no_symbols)


def test_one_pair_of_code_facts_does_not_serve_a_directory(tmp_path: Path) -> None:
    request = ModelPlanAuditComputeRequest.model_validate(
        {
            "plan_path": str(tmp_path),
            "code_facts": {"read_commit": _facts("base"), "tip": _facts("head")},
        }
    )

    result = HandlerPlanAuditCompute().handle(request)

    assert result.verdict == "ERROR"
    assert "one plan file" in str(result.error)
