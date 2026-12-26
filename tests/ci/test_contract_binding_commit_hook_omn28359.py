# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An unbound criterion is refused at commit, by the test CI runs (OMN-28359).

Only ``test_every_repo_contract_binds_every_criterion`` refused a listed
criterion with no evidence, so the push left the machine and went red in CI. A
pre-commit hook now runs that one test when a contracts file is in the commit.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.ci import test_repo_evidence_caller_workflow as binding

pytestmark = pytest.mark.unit
CONFIG = Path(__file__).resolve().parents[2] / ".pre-commit-config.yaml"
NODE_ID = (
    "tests/ci/test_repo_evidence_caller_workflow.py"
    f"::{binding.test_every_repo_contract_binds_every_criterion.__name__}"
)


def _hook() -> dict[str, Any]:
    config = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    hooks = [
        hook
        for repo in config["repos"]
        for hook in repo["hooks"]
        if NODE_ID in shlex.split(str(hook.get("entry", "")))
    ]
    assert len(hooks) == 1, f"one commit hook runs {NODE_ID}, found {len(hooks)}"
    return hooks[0]


def test_a_commit_that_changes_a_contracts_file_runs_the_binding_test() -> None:
    hook = _hook()

    assert hook["stages"] == ["pre-commit"]
    assert hook["pass_filenames"] is False
    assert re.search(hook["files"], "contracts/OMN-1.yaml")
    assert not re.search(hook["files"], "src/omnimarket/nodes/node_x/contract.yaml")


def test_the_hooked_test_refuses_one_unbound_criterion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _hook()
    contract = {
        "requirements": [{"acceptance": [{"id": "AC1"}]}],
        "dod_evidence": [{"id": "unit", "checks": []}],
    }
    (tmp_path / "contracts").mkdir()
    (tmp_path / "contracts" / "OMN-1.yaml").write_text(yaml.safe_dump(contract))
    monkeypatch.setattr(binding, "REPO_ROOT", tmp_path)

    with pytest.raises(AssertionError, match="criteria missing binds_ac"):
        binding.test_every_repo_contract_binds_every_criterion()
