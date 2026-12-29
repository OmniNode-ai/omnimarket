# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hand-over check runs omnibase_infra's Contract Sync Gate over the diff (OMN-28204 AC11).

The fixture repository carries a stand-in for the repository's own gate script with the same
interface: the changed files and commit subjects come from the environment.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    EnumHandoverVerdict,
    ModelRsdHandoverCheckResult,
)
from omnimarket.nodes.node_rsd_handover_check_effect.runtime_rsd_handover_check import (
    load_policy,
)
from tests.nodes.node_rsd_handover_check_effect.test_handover_check import (
    _check,
    _contract,
    _git,
    _repo,
    _write,
)

pytestmark = pytest.mark.unit

# The fixture contract's evidence test, red on the base as the check asks.
SHOWS_CHANGE = "def test_it():\n    assert open('value.txt').read() == '2\\n'\n"

NODE = "src/omnibase_infra/nodes/node_probe"
HANDLER = f"{NODE}/handlers/handler_probe.py"
CONTRACT = f"{NODE}/contract.yaml"
GATE = """#!/usr/bin/env bash
set -euo pipefail
[[ "${1:-}" == "--from-env" ]] || exit 1
if grep -qF '[skip-contract-sync]' <<< "${VALIDATE_PR_COMMIT_MESSAGES:-}"; then exit 0; fi
files="${VALIDATE_PR_FILES:-}"
failed=0
while IFS= read -r file; do
  [[ "$file" =~ ^src/omnibase_infra/nodes/([^/]+)/handlers/[^/]+\\.py$ ]] || continue
  node="${BASH_REMATCH[1]}"
  if ! grep -qxF "src/omnibase_infra/nodes/$node/contract.yaml" <<< "$files"; then
    echo "  NODE  $node: handler changed but contract.yaml not updated"
    failed=1
  fi
done <<< "$files"
exit $failed
"""
FINDING = "NODE  node_probe: handler changed but contract.yaml not updated"


def _infra_repo(
    tmp_path: Path,
    *,
    change_files: dict[str, str],
) -> Path:
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={
            "scripts/validate-pr-contract-sync.sh": GATE,
            ".pre-commit-config.yaml": "repos: []\n",
            HANDLER: "VALUE = 1\n",
            CONTRACT: "name: node_probe\n",
        },
        change_files={**change_files, "tests/test_value.py": SHOWS_CHANGE},
    )
    # The origin's name is what picks the repository's checks.
    _git(
        root, "remote", "set-url", "origin", "git@example.invalid:o/omnibase_infra.git"
    )
    return root


def _infra_check(root: Path) -> ModelRsdHandoverCheckResult:
    """The contract's own omnibase_infra settings, as the command resolves them."""
    policy = load_policy()
    infra = policy.repositories["omnibase_infra"]
    only = infra.model_copy(
        update={
            "commands": {"contract-sync-gate": infra.commands["contract-sync-gate"]}
        }
    )
    return _check(
        root,
        policy=policy.model_copy(update={"repositories": {"omnibase_infra": only}}),
    )


def test_a_handler_change_without_its_contract_is_named(tmp_path: Path) -> None:
    root = _infra_repo(tmp_path, change_files={HANDLER: "VALUE = 2\n"})
    result = _infra_check(root)

    assert result.line == "RSD-HANDOVER NOT-READY item=contract-sync-gate", result
    assert FINDING in result.tail


def test_a_handler_change_with_its_contract_passes(tmp_path: Path) -> None:
    root = _infra_repo(
        tmp_path,
        change_files={HANDLER: "VALUE = 2\n", CONTRACT: "name: node_probe\nv: 2\n"},
    )
    result = _infra_check(root)

    assert result.verdict is EnumHandoverVerdict.READY, result


def test_the_whole_diff_against_the_base_is_read_not_the_last_commit(
    tmp_path: Path,
) -> None:
    root = _infra_repo(tmp_path, change_files={HANDLER: "VALUE = 2\n"})
    _write(root, "note.txt", "later\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "later")
    _git(root, "push", "-q", str(tmp_path / "omnimarket.git"), "change")
    _git(root, "update-ref", "refs/remotes/origin/change", "HEAD")
    result = _infra_check(root)

    assert result.verdict is EnumHandoverVerdict.NOT_READY, result


def test_a_moved_file_counts_by_its_new_path_only(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={
            "scripts/validate-pr-contract-sync.sh": GATE,
            ".pre-commit-config.yaml": "repos: []\n",
            HANDLER: "VALUE = 1\nOTHER = 2\nTHIRD = 3\n",
        },
        change_files={"tests/test_value.py": SHOWS_CHANGE},
        push=False,
    )
    (root / "src/omnibase_infra/shared").mkdir(parents=True)
    _git(root, "mv", HANDLER, "src/omnibase_infra/shared/probe.py")
    _git(root, "commit", "-qm", "move")
    _git(root, "push", "-qu", "origin", "change")
    _git(
        root, "remote", "set-url", "origin", "git@example.invalid:o/omnibase_infra.git"
    )
    result = _infra_check(root)

    assert result.verdict is EnumHandoverVerdict.READY, result


def test_a_message_change_on_the_same_tree_is_judged_again(tmp_path: Path) -> None:
    root = _infra_repo(tmp_path, change_files={HANDLER: "VALUE = 2\n"})
    _git(root, "commit", "-q", "--amend", "-m", "change [skip-contract-sync]")
    _git(root, "update-ref", "refs/remotes/origin/change", "HEAD")
    assert _infra_check(root).verdict is EnumHandoverVerdict.READY

    _git(root, "commit", "-q", "--amend", "-m", "change")
    _git(root, "update-ref", "refs/remotes/origin/change", "HEAD")
    result = _infra_check(root)

    assert result.line == "RSD-HANDOVER NOT-READY item=contract-sync-gate", result
