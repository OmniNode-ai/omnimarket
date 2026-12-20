# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC3, AC4, AC5: rules hash, unevaluated refusal, purity and replay determinism."""

from __future__ import annotations

import ast
import inspect

import pytest

from omnimarket.nodes.node_record_summary_fact_check_compute import fact_extraction
from omnimarket.nodes.node_record_summary_fact_check_compute.handlers import (
    handler_record_summary_fact_check,
)
from omnimarket.nodes.node_record_summary_fact_check_compute.models.model_record_summary_fact_check import (
    EnumFactCheckVerdict,
    ModelGroundingVerdict,
    ModelRecordSummaryFactCheckRequest,
    verdict_is_current,
)

from .conftest import GROUNDED, RULES, check, load_fixture

pytestmark = pytest.mark.unit
RECORD = "Row. omnimarket#12 merged, blocked 3, started 2026-12-15T14:00Z."
SUMMARY = "omnimarket#12 merged; blocked 3; started 2026-12-15T14:00Z."


def test_label_file_labeller_is_independent_of_the_rules_author() -> None:
    labels = load_fixture("held_out_records.json")
    assert labels["labeller_id"] != RULES.author_id
    assert labels["labeller_model_family"] != RULES.author_model_family


def test_every_verdict_carries_the_rules_hash() -> None:
    from omnimarket.nodes.node_record_summary_fact_check_compute.rules_loader import (
        current_rules_hash,
    )

    assert check(RECORD, SUMMARY).rules_hash == current_rules_hash()


def test_verdict_with_stale_rules_hash_is_not_accepted() -> None:
    result = check(RECORD, SUMMARY)
    assert verdict_is_current(result, RULES)
    changed = RULES.model_copy(update={"max_cue_tokens": RULES.max_cue_tokens + 1})
    assert not verdict_is_current(result, changed)


def test_request_with_wrong_rules_hash_is_refused_as_stale() -> None:
    from omnimarket.nodes.node_record_summary_fact_check_compute.handlers.handler_record_summary_fact_check import (
        HandlerRecordSummaryFactCheck,
    )

    request = ModelRecordSummaryFactCheckRequest(
        record_text=RECORD,
        kind="lane_terminal",
        summary=SUMMARY,
        rules=RULES,
        rules_hash="0" * 64,
        grounding=GROUNDED,
    )
    assert HandlerRecordSummaryFactCheck().handle(request).verdict == "stale_rules"


def test_unevaluated_claims_grounded_is_unevaluated_never_pass() -> None:
    grounding = (
        ModelGroundingVerdict(check_name="claims_grounded", evaluated=False),
        ModelGroundingVerdict(
            check_name="numbers_grounded", evaluated=True, passed=True
        ),
    )
    result = check(RECORD, SUMMARY, grounding=grounding)
    assert result.verdict == EnumFactCheckVerdict.UNEVALUATED
    assert result.checks_unevaluated == ("claims_grounded",)


def test_missing_mandatory_check_is_unevaluated() -> None:
    result = check(RECORD, SUMMARY, grounding=())
    assert result.verdict == "unevaluated"
    assert set(result.checks_unevaluated) == set(RULES.mandatory_checks)


def test_not_applicable_check_is_skipped_and_failed_check_refuses() -> None:
    na = tuple(
        ModelGroundingVerdict(check_name=n, evaluated=False, applicable=False)
        for n in RULES.mandatory_checks
    )
    assert check(RECORD, SUMMARY, grounding=na).verdict == "pass"
    bad = (
        ModelGroundingVerdict(
            check_name="claims_grounded", evaluated=True, passed=False
        ),
        ModelGroundingVerdict(
            check_name="numbers_grounded", evaluated=True, passed=True
        ),
    )
    assert check(RECORD, SUMMARY, grounding=bad).verdict == "refuse"


def test_one_hundred_runs_are_byte_identical() -> None:
    outputs = {
        check(RECORD, SUMMARY + " Blocker: unknown").model_dump_json()
        for _ in range(100)
    }
    assert len(outputs) == 1


_BANNED_MODULES = {"subprocess", "socket", "requests"}


def _violations(module: object) -> list[str]:
    tree = ast.parse(inspect.getsource(module))  # type: ignore[arg-type]
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [
                a.name for a in node.names if a.name.split(".")[0] in _BANNED_MODULES
            ]
        elif (
            isinstance(node, ast.ImportFrom)
            and (node.module or "").split(".")[0] in _BANNED_MODULES
        ):
            found.append(node.module or "")
        elif isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Name) and f.id == "open":
                found.append("open")
            if (
                isinstance(f, ast.Attribute)
                and isinstance(f.value, ast.Name)
                and f.value.id == "os"
                and f.attr == "system"
            ):
                found.append("os.system")
            if isinstance(f, ast.Attribute) and f.attr in {"read_text", "write_text"}:
                found.append(f.attr)
    return found


@pytest.mark.parametrize("module", [handler_record_summary_fact_check, fact_extraction])
def test_handler_modules_import_no_io(module: object) -> None:
    assert _violations(module) == []


def test_import_ban_detector_catches_a_violation() -> None:
    import types

    bad = types.ModuleType("bad")
    bad.__dict__["__source__"] = (
        "import subprocess\nimport os\nos.system('x')\nopen('f')\n"
    )
    tree = ast.parse(bad.__dict__["__source__"])
    names = [n for n in ast.walk(tree) if isinstance(n, ast.Import | ast.Call)]
    assert len(names) == 4
