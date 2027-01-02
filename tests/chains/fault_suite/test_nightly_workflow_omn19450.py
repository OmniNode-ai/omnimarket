# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-19450 AC2: the fault suite runs on a schedule and publishes its result.

Reads delegation-fault-suite-nightly.yml and checks that it is scheduled, runs
this suite against ``dev``, writes a per-case job summary and keeps the JUnit
report as an artifact. The same run also holds the tests of finished work
(OMN-28736). The freshness of the newest scheduled run is read from the
workflow's run list, not from this test.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

_WORKFLOW = (
    Path(__file__).resolve().parents[3]
    / ".github"
    / "workflows"
    / "delegation-fault-suite-nightly.yml"
)

_HOOK_TESTS = (
    "src/omnimarket/nodes/node_hook_delegate_effect/tests/test_hook_project_folder.py"
)
#: The tests of finished work that this nightly run repeats.
_FINISHED_WORK = (
    # OMN-28736: a task uses the customer's whole model list.
    "tests/unit/delegation/test_customer_model_list_omn28736.py",
    "tests/unit/delegation/test_customer_model_list_local_omn28736.py",
    "tests/unit/delegation/test_receipt_names_refused_models_omn28736.py",
    "tests/unit/delegation/test_file_tools_second_call_omn28736.py",
    # OMN-26992: a replaced provider key is not used again.
    "tests/unit/delegation/test_omn26992_key_slot_revision.py",
    "tests/unit/delegation/test_omn26992_late_save_route.py",
    # OMN-28191: a prompt from the plugin gets the open project's folder.
    f"{_HOOK_TESTS}::test_project_folder_is_offered_and_read",
    f"{_HOOK_TESTS}::test_import_path_holds_no_file_of_the_project",
    f"{_HOOK_TESTS}::test_secret_files_of_the_project_never_reach_the_model",
)


def _steps() -> list[dict[str, Any]]:
    workflow: dict[str, Any] = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))
    steps: list[dict[str, Any]] = workflow["jobs"]["fault-suite"]["steps"]
    return steps


def test_the_nightly_workflow_is_scheduled_without_a_pull_request_trigger() -> None:
    workflow: dict[str, Any] = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))
    # PyYAML reads the bare `on:` key as the boolean True.
    triggers: dict[str, Any] = workflow[True]
    assert [entry["cron"] for entry in triggers["schedule"]] == ["45 6 * * *"]
    assert "pull_request" not in triggers


def test_the_nightly_workflow_runs_the_fault_suite_on_dev() -> None:
    steps = _steps()
    checkout = next(
        s for s in steps if str(s.get("uses", "")).startswith("actions/checkout@")
    )
    assert checkout["with"]["ref"] == "dev"
    run = next(s for s in steps if s.get("name") == "Run the five-fault suite")["run"]
    assert "uv run pytest tests/chains/fault_suite" in run
    assert "--junitxml=delegation_fault_suite_junit.xml" in run


@pytest.mark.parametrize("path", _FINISHED_WORK)
def test_the_nightly_workflow_also_runs_the_tests_of_finished_work(path: str) -> None:
    """A test that leaves the command, or that is moved, ends its nightly check."""
    run = next(s for s in _steps() if s.get("name") == "Run the five-fault suite")[
        "run"
    ]
    assert path in run.split()
    file, _, test = path.partition("::")
    source = (_WORKFLOW.parents[2] / file).read_text(encoding="utf-8")
    assert f"def {test or 'test_'}" in source


def test_the_nightly_workflow_publishes_a_summary_and_the_junit_artifact() -> None:
    steps = _steps()
    summary = next(s for s in steps if s.get("name") == "Publish the per-case result")
    assert summary["if"] == "always()"
    assert "GITHUB_STEP_SUMMARY" in summary["run"]
    upload = next(s for s in steps if s.get("name") == "Upload JUnit report")
    assert upload["if"] == "always()"
    assert str(upload["uses"]).startswith("actions/upload-artifact@")
    assert upload["with"]["name"] == "delegation-fault-suite-junit"
    assert upload["with"]["path"] == "delegation_fault_suite_junit.xml"
