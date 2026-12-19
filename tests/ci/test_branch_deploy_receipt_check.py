# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A dev runtime change is handed off only with a branch-deploy receipt at its exact head.

Operator ruling 2026-12-01T12:12:45Z: a dev runtime fix is deployed from its branch, not
after it merges. Known-bad input: a runtime change whose hand-off names no receipt, a
receipt for another head, or a receipt that did not deploy. Known-good: the same change
with a ``Branch-deploy:`` line at its head, or a change that touches no runtime path.
"""

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_branch_deploy_receipt_check_effect.handlers.handler_branch_deploy_receipt_check import (
    HandlerBranchDeployReceiptCheck,
)
from omnimarket.nodes.node_branch_deploy_receipt_check_effect.models.model_branch_deploy_receipt_check import (
    ModelBranchDeployReceiptCheckRequest,
)
from omnimarket.nodes.node_branch_deploy_receipt_check_effect.runtime_branch_deploy_receipt_check import (
    main,
)
from tests.ci.lint_jobs import lint_steps

ROOT = Path(__file__).resolve().parents[2]
HEAD = "0123456789abcdef0123456789abcdef01234567"
OTHER = "fedcba9876543210fedcba9876543210fedcba98"
RECEIPT_ID = "4f1c1d1e-7a6b-4c52-9f0e-1a2b3c4d5e6f"
RUNTIME_FILE = "src/omnimarket/nodes/node_example_effect/handlers/handler_example.py"


def receipt(head: str = HEAD, outcome: str = "deployed") -> str:
    return f"Branch-deploy: head={head} receipt={RECEIPT_ID} outcome={outcome}"


def check(changed: list[str], *texts: str, head: str = HEAD):
    return HandlerBranchDeployReceiptCheck().handle(
        ModelBranchDeployReceiptCheckRequest(
            changed_files=tuple(changed), hand_off_texts=tuple(texts), head_sha=head
        )
    )


def test_runtime_change_with_no_receipt_is_refused():
    result = check([RUNTIME_FILE], "Lab: ran it on the dev lane and it passed.")
    assert result.admitted is False
    assert result.exit_code == 1
    assert "names no branch-deploy receipt" in result.output_lines[0]


def test_runtime_change_with_receipt_at_exact_head_is_admitted():
    result = check([RUNTIME_FILE], "Lab: ran it.\n" + receipt())
    assert result.admitted is True
    assert result.exit_code == 0


def test_receipt_for_an_earlier_head_is_refused():
    result = check([RUNTIME_FILE], receipt(head=OTHER))
    assert result.admitted is False
    assert OTHER in result.output_lines[0]
    assert HEAD in result.output_lines[0]


@pytest.mark.parametrize("outcome", ["rolled_back", "failed", ""])
def test_receipt_of_a_deploy_that_did_not_land_is_refused(outcome):
    assert check([RUNTIME_FILE], receipt(outcome=outcome)).admitted is False


def test_receipt_may_sit_in_a_later_hand_off_comment():
    assert check([RUNTIME_FILE], "body without it", receipt()).admitted is True


def test_abbreviated_head_is_not_an_exact_head():
    assert check([RUNTIME_FILE], receipt(head=HEAD[:12])).admitted is False


@pytest.mark.parametrize(
    "path",
    [
        "docs/guide.md",
        "tests/ci/test_something.py",
        ".github/workflows/ci.yml",
        "contracts/OMN-1.yaml",
        "src/omnimarket/nodes/node_example_effect/README.md",
    ],
)
def test_change_touching_no_runtime_path_needs_no_receipt(path):
    assert check([path]).admitted is True


@pytest.mark.parametrize("path", [RUNTIME_FILE, "Dockerfile.runtime"])
def test_runtime_paths_are_recognised(path):
    assert check([path]).admitted is False


def test_cli_reads_the_hand_off_files(tmp_path):
    changed = tmp_path / "changed.txt"
    changed.write_text(RUNTIME_FILE + "\n")
    comments = tmp_path / "comments.txt"
    comments.write_text("nothing here\n")
    body = tmp_path / "body.txt"
    body.write_text("Lab: ran it")
    argv = [
        "--head-sha",
        HEAD,
        "--changed-files",
        str(changed),
        "--body-file",
        str(body),
        "--comments-file",
        str(comments),
    ]
    assert main(argv) == 1
    comments.write_text(receipt() + "\n")
    assert main(argv) == 0


def test_cli_outside_a_pull_request_has_nothing_to_judge(tmp_path):
    changed = tmp_path / "changed.txt"
    changed.write_text(RUNTIME_FILE + "\n")
    assert main(["--changed-files", str(changed)]) == 0


def test_check_runs_in_hook_and_required_ci_lint():
    config = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text())
    hook = next(
        hook
        for repo in config["repos"]
        for hook in repo["hooks"]
        if hook["id"] == "branch-deploy-receipt-check"
    )
    command = "python -m omnimarket.nodes.node_branch_deploy_receipt_check_effect"
    assert command in hook["entry"]
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    assert any(command in step.get("run", "") for step in lint_steps(ci))
    assert any(
        "tests/ci/test_branch_deploy_receipt_check.py" in step.get("run", "")
        for step in lint_steps(ci)
    )
