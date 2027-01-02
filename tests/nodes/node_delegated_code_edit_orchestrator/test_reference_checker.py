# SPDX-FileCopyrightText: 2027 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Known-answer checks count results but disclose no private hook output."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from omnimarket.cli import cli_code_edit
from omnimarket.handlers.handler_reference_evidence import (
    check_reference,
    gate_counts,
)
from tests.nodes.node_delegated_code_edit_orchestrator.test_handler_delegated_code_edit_orchestrator import (
    _request,
)
from tests.unit.cli.test_cli_code_edit import _git, _scripted, _tree

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("report", "counts"),
    [
        ("lint...Passed\ncheck...(no files to check)Skipped\n", (1, 1, 0)),
        ("lint...Failed\ncheck...Passed\n", (1, 0, 1)),
        ("RC 0 passed 19 skipped 4 failed 0\n", (19, 4, 0)),
        ("check...Skipped\n", (0, 1, 0)),
        ("lint...Passed\nRC 0 passed 1 skipped 0 failed 0\n", (1, 0, 0)),
    ],
)
def test_count_observed_hooks(report: str, counts: tuple[int, int, int]) -> None:
    assert gate_counts(report, 0) == counts


@pytest.mark.parametrize(
    "report",
    [
        "",
        "all green",
        "RC 1 passed 1 skipped 0 failed 0",
        "RC 0 passed 1 skipped 0 failed 0\nRC 0 passed 2 skipped 0 failed 0",
        "lint...Failed\nRC 0 passed 1 skipped 0 failed 0",
        "not an outcome: RC 0 passed 13 skipped 0 failed 0",
    ],
)
def test_refuse_unmeasured_or_conflicting_results(report: str) -> None:
    with pytest.raises(ValueError, match="counts"):
        gate_counts(report, 0)


def test_right_answer_stays_private(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The prompt shows the asked file; no line of the right answer is in it."""
    marker = "marker_line_only_the_right_answer_holds"
    state = tmp_path / "state"
    state.mkdir()
    tree = _tree(tmp_path)
    (tree / ".pre-commit-config.yaml").write_text(
        "repos:\n- repo: local\n  hooks:\n  - id: value\n    name: value check\n"
        "    entry: grep -q 'VALUE = 1' src/m.py\n    language: system\n"
        "    pass_filenames: false\n"
    )
    _git(tree, "add", ".")
    _git(tree, "commit", "-qm", "declare check")
    _git(tree, "branch", "base-test")
    answer = tmp_path / "answer"
    _git(tree, "clone", "--no-local", str(tree), str(answer))
    (answer / "src/m.py").write_text(f"VALUE = 1\n# {marker}\n")
    _git(answer, "add", ".")
    request = _request(
        workspace_root=str(tree),
        max_turns=1,
        context_paths=("src/m.py",),
        checks=(cli_code_edit.parse_check("value=grep -q 'VALUE = 1' src/m.py"),),
    )
    proof = check_reference(
        request,
        answer=answer,
        base_ref="refs/remotes/origin/base-test",
        state_root=state,
    )
    task = tmp_path / "job.json"
    task.write_text(
        request.model_copy(
            update={"reference_id": proof.reference_id}
        ).model_dump_json()
    )
    sent: list[list[str]] = []
    finish: dict[str, object] = {"actions": [{"tool": "finish", "summary": "done"}]}
    reply = _scripted(state, [finish], sent)
    prompt_texts: list[str] = []

    def keep_prompt(argv: list[str]) -> subprocess.CompletedProcess[str]:
        named = Path(argv[argv.index("--prompt-file") + 1])
        prompt_texts.append(named.read_text())
        result: subprocess.CompletedProcess[str] = reply(argv)
        return result

    monkeypatch.setattr(cli_code_edit, "delegate_runner", lambda: keep_prompt)

    ran = CliRunner().invoke(
        cli_code_edit.code_edit_group,
        [
            "run",
            "--request",
            str(task),
            "--state-root",
            str(state),
            "--onex",
            "/bin/onex",
        ],
    )

    assert len(sent) == 1
    prompts = " ".join(prompt_texts + sent[0])
    assert marker not in prompts
    assert "VALUE = 0" in prompts
    assert marker not in ran.output
    stored = [path for path in state.rglob("*") if path.is_file()]
    assert any(path.name == "loop_receipt.json" for path in stored)
    assert not [path for path in stored if marker.encode() in path.read_bytes()]
