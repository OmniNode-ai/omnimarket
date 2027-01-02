# SPDX-FileCopyrightText: 2027 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Resume the actual CLI with an isolated delegate and a local commit check."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from omnimarket.cli import cli_code_edit
from omnimarket.handlers.handler_reference_evidence import (
    check_reference,
)
from tests.nodes.node_delegated_code_edit_orchestrator.test_handler_delegated_code_edit_orchestrator import (
    _request,
)
from tests.unit.cli.test_cli_code_edit import _git, _scripted, _tree


@pytest.mark.unit
@pytest.mark.parametrize(
    "mode", ["intact", "withdrawn", "previous_edit", "external_edit"]
)
def test_bound_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    state = tmp_path / "state"
    state.mkdir()
    tree = _tree(tmp_path)
    (tree / ".pre-commit-config.yaml").write_text(
        "repos:\n- repo: local\n  hooks:\n  - id: private\n    name: value check\n"
        "    entry: grep -q 'VALUE = 1' src/m.py\n    language: system\n    pass_filenames: false\n"
    )
    _git(tree, "add", ".")
    _git(tree, "commit", "-qm", "declare check")
    _git(tree, "branch", "base-test")
    answer = tmp_path / "isolated"
    _git(tree, "clone", "--no-local", str(tree), str(answer))
    (answer / "src/m.py").write_text("VALUE = 1\n# only_the_reference_has_this_line\n")
    _git(answer, "add", ".")
    request = _request(
        workspace_root=str(tree),
        max_turns=4,
        checks=(cli_code_edit.parse_check("value=grep -q 'VALUE = 1' src/m.py"),),
    )
    proof = check_reference(
        request,
        answer=answer,
        base_ref="refs/remotes/origin/base-test",
        state_root=state,
    )
    assert proof.rc == 0
    assert proof.passed == 1
    task = tmp_path / "job.json"
    task.write_text(
        request.model_copy(
            update={"reference_id": proof.reference_id}
        ).model_dump_json()
    )
    cli = CliRunner()
    common = ["--state-root", str(state), "--onex", "/bin/onex"]
    turns: list[list[str]] = []
    write = {"tool": "write", "file_path": "src/m.py", "content": "VALUE = 1\n"}
    reply = _scripted(state, [{"actions": [write]}], turns)

    def interrupted(argv: list[str]) -> subprocess.CompletedProcess[str]:
        if mode in ("previous_edit", "external_edit") and not turns:
            result: subprocess.CompletedProcess[str] = reply(argv)
            return result
        return subprocess.CompletedProcess(argv, 1, "", "test interruption")

    monkeypatch.setattr(cli_code_edit, "delegate_runner", lambda: interrupted)
    first = cli.invoke(
        cli_code_edit.code_edit_group, ["run", "--request", str(task), *common]
    )
    assert first.exit_code == 3, (first.exit_code, type(first.exception))
    details = json.loads(first.output)
    assert details["resumable"], (details["status"], details["detail"])
    run_id = details["loop_run_id"]
    path = state / "runs" / run_id / "loop_receipt.json"
    saved = json.loads(path.read_text())
    assert saved["precheck"] == "passed"
    assert saved["request"]["reference_id"] == proof.reference_id
    assert saved["verified_frame"] == proof.binding.frame
    assert (saved["frame_at_pause"] != proof.binding.frame) == bool(turns)
    if mode == "external_edit":
        assert (tree / "src/m.py").read_text() == "VALUE = 1\n"
        (tree / "src/m.py").write_text("VALUE = 2\n")
    if mode == "withdrawn":
        (state / "reference-checks" / f"{proof.reference_id}.json").rename(
            tmp_path / "withdrawn"
        )
    second: list[list[str]] = []
    actions = ([] if turns else [write]) + [{"tool": "finish", "summary": "changed"}]
    monkeypatch.setattr(
        cli_code_edit,
        "delegate_runner",
        lambda: _scripted(state, [{"actions": actions}], second),
    )
    resumed = cli.invoke(
        cli_code_edit.code_edit_group, ["run", "--resume", run_id, *common]
    )
    assert "only_the_reference_has_this_line" not in path.read_text()
    if mode == "external_edit":
        assert resumed.exit_code != 0
        assert "diff changed" in resumed.output
        assert not second
        assert (tree / "src/m.py").read_text() == "VALUE = 2\n"
        assert json.loads(path.read_text()) == saved
        return
    after = json.loads(path.read_text())

    if mode == "withdrawn":
        assert after["precheck"] == "missing_proof"
        assert not second
    else:
        assert resumed.exit_code == 0, after["precheck"]
        assert len(second) == 1
