# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25969: per-test duration records do not make a tests-only diff need a control.

The hosted gate (omnibase_core receipt-gate.yml) reads ``TEST_SIDE``, ``TEST_RECORDS``
and the cited contract to judge a diff tests-only. These tests pin that omnimarket
reads the same patterns from one module, and that a product change still needs the
control. The gate is a shell step in another repository, so its two patterns are
spelled here and compared (no skip on a missing clone).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.delegated_test_loop.must_fail_control import (
    ModelMustFailRunRequest,
    ModelMustFailRunResult,
    evaluate_must_fail_control,
)
from omnimarket.delegated_test_loop.must_fail_models import (
    EnumMustFailImpossibleReason,
    ModelMustFailControl,
    ModelPrChangedFile,
    ModelPrDiffFacts,
)

pytestmark = pytest.mark.unit

TEST_FILE = "tests/unit/test_new.py"
RECORD = "config/test_file_durations.d/tests__unit__test_new.json"
CONTRACT = "contracts/OMN-1.yaml"

PASSED_XML = (
    '<testsuite tests="1" failures="0" errors="0" skipped="0">'
    '<testcase classname="tests.unit.test_new" name="test_x"/></testsuite>'
)


class _Runner:
    def __init__(self) -> None:
        self.requests: list[ModelMustFailRunRequest] = []

    def handle(self, request: ModelMustFailRunRequest) -> ModelMustFailRunResult:
        self.requests.append(request)
        return ModelMustFailRunResult(junit_xml=PASSED_XML, exit_code=0)


def _control(paths: list[str]) -> tuple[ModelMustFailControl, _Runner]:
    runner = _Runner()
    control = evaluate_must_fail_control(
        item={"id": "dod-1", "description": "x"},
        command=f"uv run pytest {TEST_FILE} -q",
        facts=ModelPrDiffFacts(
            repo="OmniNode-ai/omnimarket",
            pr_number=1,
            merge_commit_sha="b" * 40,
            parent_commit_sha="a" * 40,
            changed_files=tuple(
                ModelPrChangedFile(path=p, status="added") for p in paths
            ),
        ),
        runner=runner,
        repo_dir=Path("."),
        timeout_seconds=30,
        cited_tickets=("OMN-1",),
    )
    return control, runner


def test_test_contract_and_record_read_test_only_diff() -> None:
    control, runner = _control([TEST_FILE, CONTRACT, RECORD])
    assert control.impossible_reason is EnumMustFailImpossibleReason.TEST_ONLY_DIFF
    assert runner.requests == []


@pytest.mark.parametrize(
    "extra",
    [
        "src/pkg/module.py",
        "config/test_file_durations.json",
        "contracts/OMN-2.yaml",
        "config/test_file_durations.d/nested/x.json",
    ],
)
def test_a_product_path_still_requires_the_control(extra: str) -> None:
    control, runner = _control([TEST_FILE, RECORD, extra])
    assert control.impossible_reason is None
    assert len(runner.requests) == 1
    # The records travel with the tests onto the earlier tree, as in the hosted step.
    assert RECORD in runner.requests[0].overlay_paths


def test_the_replay_mirror_reads_the_same_rule() -> None:
    from omnimarket.nodes.node_dod_verify.services.occ_replay import (
        control_checkout_paths,
        is_test_only_diff,
    )

    assert is_test_only_diff([TEST_FILE, CONTRACT, RECORD], ["OMN-1"])
    assert not is_test_only_diff([RECORD, CONTRACT], ["OMN-1"])
    assert not is_test_only_diff([TEST_FILE, RECORD, "src/pkg/m.py"], ["OMN-1"])
    assert control_checkout_paths([TEST_FILE, RECORD], ["OMN-1"]) == (
        [TEST_FILE, RECORD],
        1,
    )


def test_the_patterns_are_the_hosted_gates() -> None:
    from omnimarket.models.test_side_paths import (
        TEST_RECORDS_PATTERN,
        TEST_SIDE_PATTERN,
    )

    assert TEST_SIDE_PATTERN.pattern == (
        r"^tests?/|/tests?/|(^|/)conftest\.py$|(^|/)test_[^/]*\.py$|_test\.py$"
    )
    assert TEST_RECORDS_PATTERN.pattern == (
        r"^config/test_file_durations\.d/[^/]+\.json$"
    )
