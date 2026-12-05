# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-17427: the hook push rehearsal caller runs on a hook change.

``.github/workflows/hook-push-rehearsal.yml`` calls omnibase_core's reusable
hook push rehearsal at an immutable full-SHA pin on every pull request and
merge-queue entry. Its ``path-regex`` matches every path that changes the
pre-push set (the pre-commit config, the hook scripts and the caller itself)
and no ordinary source path, and its ``sample-file`` is a Python source file in the package.
"""

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_ticket_contract_prerequisite_effect.handlers.handler_integration_proof import (
    runtime_paths,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CALLER = REPO_ROOT / ".github" / "workflows" / "hook-push-rehearsal.yml"
REUSABLE = "OmniNode-ai/omnibase_core/.github/workflows/hook-push-rehearsal.yml"


def _job() -> dict[str, Any]:
    workflow = yaml.safe_load(CALLER.read_text(encoding="utf-8"))
    jobs = workflow["jobs"]
    assert list(jobs) == ["hook-push-rehearsal"]
    job: dict[str, Any] = jobs["hook-push-rehearsal"]
    return job


def test_caller_runs_on_pull_request_and_merge_group() -> None:
    workflow = yaml.safe_load(CALLER.read_text(encoding="utf-8"))
    # PyYAML reads the bare ``on`` key as the boolean True.
    triggers = workflow.get("on", workflow.get(True))
    assert set(triggers) == {"pull_request", "merge_group"}


def test_caller_pins_the_reusable_at_a_dev_merge_tag() -> None:
    uses = str(_job()["uses"])
    path, _, ref = uses.partition("@")
    assert path == REUSABLE
    assert re.fullmatch(r"dev-\d{14}-[0-9a-f]{12}", ref)


@pytest.mark.parametrize(
    "changed_path",
    [
        ".pre-commit-config.yaml",
        ".pre-commit-hooks.yaml",
        ".pre-commit-hooks/check.py",
        "scripts/hooks/prepush_smart_tests.sh",
        ".github/workflows/hook-push-rehearsal.yml",
    ],
)
def test_path_regex_matches_hook_paths(changed_path: str) -> None:
    regex = str(_job()["with"]["path-regex"])
    assert re.search(regex, changed_path)


@pytest.mark.parametrize(
    "changed_path",
    ["src/omnimarket/adapters/adk/models.py", "README.md", "contracts/OMN-17427.yaml"],
)
def test_path_regex_skips_other_paths(changed_path: str) -> None:
    regex = str(_job()["with"]["path-regex"])
    assert not re.search(regex, changed_path)


def test_sample_file_is_a_python_source_file() -> None:
    sample = str(_job()["with"]["sample-file"])
    assert sample.startswith("src/omnimarket/")
    assert sample.endswith(".py")
    assert (REPO_ROOT / sample).is_file()


def test_sample_exercises_python_hooks_without_a_synthetic_runtime_change() -> None:
    sample = str(_job()["with"]["sample-file"])
    pre_commit = yaml.safe_load(
        (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    )
    mypy_hook = next(
        hook
        for repo in pre_commit["repos"]
        for hook in repo.get("hooks") or []
        if hook["id"] == "mypy-type-check"
    )
    assert "pre-push" in mypy_hook["stages"]
    assert re.search(mypy_hook["files"], sample)
    assert runtime_paths((sample,)) == ()


def test_caller_supplies_the_omnibase_infra_sibling_the_pre_push_set_reads() -> None:
    # The Topic Naming Lint pre-push hook (scripts/validation/run_topic_lint.sh) runs
    # omnibase_infra's lint_topic_names.py; without the sibling the rehearsal refuses the push.
    siblings = str(_job()["with"]["sibling-repositories"]).split()
    assert "omnibase_infra" in siblings
