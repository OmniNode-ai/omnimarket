# SPDX-FileCopyrightText: 2027 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Exercise real local hooks in an independent answer repository."""

from __future__ import annotations

import shlex
import sys
from functools import partial
from pathlib import Path

import pytest

from omnimarket.handlers.handler_reference_evidence import (
    check_reference,
    read_reference,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator import (
    HandlerDelegatedCodeEditOrchestrator,
)
from tests.nodes.node_delegated_code_edit_orchestrator.test_code_job_events import (
    Publisher,
)
from tests.nodes.node_delegated_code_edit_orchestrator.test_handler_delegated_code_edit_orchestrator import (
    FakePorts,
    _a,
    _reply,
    _request,
)
from tests.unit.cli.test_cli_code_edit import _git, _tree

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(("command", "calls"), [("true", [1]), ("false", [])])
def test_right_answer_stays_private_around_local_check(
    tmp_path: Path, command: str, calls: list[int]
) -> None:
    work = _tree(tmp_path)
    (work / ".pre-commit-config.yaml").write_text(
        "repos:\n- repo: local\n  hooks:\n  - id: known\n    name: answer check\n"
        f"    entry: {command!r}\n    language: system\n    pass_filenames: false\n"
    )
    _git(work, "add", ".")
    _git(work, "commit", "-qm", "declare local check")
    _git(work, "branch", "base-for-test")
    answer = tmp_path / "answer"
    _git(work, "clone", "--no-local", str(work), str(answer))
    sentinel = "private_known_answer_28992"
    (answer / "src/m.py").write_text(f"{sentinel} = 1\n")
    _git(answer, "add", ".")
    request = _request(workspace_root=str(work), max_turns=1)
    proof = check_reference(
        request,
        answer=answer,
        base_ref="refs/remotes/origin/base-for-test",
        state_root=tmp_path,
    )
    request = request.model_copy(update={"reference_id": proof.reference_id})
    ports = FakePorts([_reply(1, _a("finish"))])
    publisher = Publisher([])
    HandlerDelegatedCodeEditOrchestrator(
        ports,
        events=publisher,
        reference_reader=partial(read_reference, state_root=tmp_path),
    ).run(request)
    assert ports.delegate_turns == calls
    assert bool(publisher.sent) == bool(calls)
    assert sentinel not in repr((proof, ports.prompts, ports.receipts, publisher.sent))
    assert ports.receipts[request.correlation_id]["precheck"] == (
        "passed" if calls else "checks_failed"
    )


@pytest.mark.parametrize("recorded", [False, True])
def test_added_test_needs_duration_before_generation(
    tmp_path: Path, recorded: bool
) -> None:
    """Exercise the repository's own staged duration check in a miniature fixture."""
    work = _tree(tmp_path)
    (work / "config").mkdir()
    (work / "config/test_file_durations.json").write_text(
        '{"tests/test_answer.py": 0.25}'
        if recorded
        else '{"tests/test_other.py": 0.25}'
    )
    command = shlex.join(
        [
            sys.executable,
            "-m",
            "omnimarket.nodes.node_test_duration_record_check_effect.runtime_test_duration_record_check",
            "--staged",
        ]
    )
    (work / ".pre-commit-config.yaml").write_text(
        "repos:\n- repo: local\n  hooks:\n  - id: duration\n    name: test timing\n"
        f"    entry: {command!r}\n    language: system\n    pass_filenames: false\n"
    )
    _git(work, "add", ".")
    _git(work, "commit", "-qm", "declare timing policy")
    _git(work, "branch", "base-for-test")
    answer = tmp_path / "answer"
    _git(work, "clone", "--no-local", str(work), str(answer))
    (answer / "tests").mkdir()
    (answer / "tests/test_answer.py").write_text(
        "def test_private():\n    assert 6 * 7 == 42\n"
    )
    _git(answer, "add", ".")
    request = _request(
        workspace_root=str(work), max_turns=1, writable_globs=("tests/*.py",)
    )
    proof = check_reference(
        request,
        answer=answer,
        base_ref="refs/remotes/origin/base-for-test",
        state_root=tmp_path,
    )
    assert (proof.passed, proof.failed) == ((1, 0) if recorded else (0, 1))
    ports = FakePorts([_reply(1, _a("finish"))])
    HandlerDelegatedCodeEditOrchestrator(
        ports,
        events=Publisher([]),
        reference_reader=partial(read_reference, state_root=tmp_path),
    ).run(request.model_copy(update={"reference_id": proof.reference_id}))
    assert ports.delegate_turns == ([1] if recorded else [])
