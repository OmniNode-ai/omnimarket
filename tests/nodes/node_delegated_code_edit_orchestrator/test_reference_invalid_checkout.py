# SPDX-FileCopyrightText: 2027 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A bad checkout must not become a verdict against generated code."""

from __future__ import annotations

import subprocess
from functools import partial
from pathlib import Path

import pytest

from omnimarket.handlers.handler_reference_evidence import (
    check_reference,
    current_binding,
    proof_id,
    read_reference,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator import (
    HandlerDelegatedCodeEditOrchestrator,
)
from tests.nodes.node_delegated_code_edit_orchestrator.test_handler_delegated_code_edit_orchestrator import (
    FakePorts,
    _request,
)
from tests.nodes.node_delegated_code_edit_orchestrator.test_reference_decision import (
    _RECORD,
)
from tests.unit.cli.test_cli_code_edit import _git, _tree

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "fault",
    ["missing_branch", "outside", "unlisted", "unstaged", "missing_change"],
)
def test_right_answer_stays_private_to_writable_files(
    tmp_path: Path, fault: str
) -> None:
    work = _tree(tmp_path)
    answer = tmp_path / "answer"
    _git(work, "clone", "--no-local", str(work), str(answer))
    branch = "refs/heads/test-base"
    if fault != "missing_branch":
        _git(answer, "branch", "test-base")
    if fault != "missing_change":
        target = "outside.py" if fault == "outside" else "src/m.py"
        (answer / target).write_text("VALUE = 42\n")
    if fault != "unstaged":
        _git(answer, "add", ".")
    listed = ("src/other.py",) if fault == "unlisted" else ()
    error = subprocess.CalledProcessError if fault == "missing_branch" else ValueError
    with pytest.raises(error) as raised:
        check_reference(
            _request(workspace_root=str(work), file_list=listed),
            answer=answer,
            base_ref=branch,
            state_root=tmp_path,
        )
    if fault == "missing_branch":
        assert "show-ref" in str(raised.value)
    else:
        assert str(raised.value) == (
            "reference must be fully staged"
            if fault == "unstaged"
            else "invalid reference scope"
        )
    assert not (tmp_path / "reference-checks").exists()


def test_unreadable_object_store_is_infrastructure_failure(tmp_path: Path) -> None:
    work = _tree(tmp_path)
    request = _request(workspace_root=str(work))
    proof = _RECORD.model_copy(update={"binding": current_binding(request)})
    key = proof_id(proof)
    record = tmp_path / "reference-checks" / f"{key}.json"
    record.parent.mkdir()
    record.write_text(proof.model_copy(update={"reference_id": key}).model_dump_json())
    (work / ".git/objects").rename(tmp_path / "objects-offline")
    ports = FakePorts([])
    request = request.model_copy(update={"reference_id": key})
    HandlerDelegatedCodeEditOrchestrator(
        ports, reference_reader=partial(read_reference, state_root=tmp_path)
    ).run(request)
    assert ports.delegate_turns == []
    assert ports.receipts[request.correlation_id]["precheck"] == "unresolved_base"
