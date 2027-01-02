# SPDX-FileCopyrightText: 2027 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The private gate record must belong to exactly this job."""

from __future__ import annotations

from functools import partial
from pathlib import Path

import pytest

from omnimarket.handlers.handler_reference_evidence import (
    current_binding,
    proof_id,
    read_reference,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator import (
    HandlerDelegatedCodeEditOrchestrator,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers.handler_delegated_code_edit_orchestrator import (
    reference_precheck,
)
from tests.nodes.node_delegated_code_edit_orchestrator.test_handler_delegated_code_edit_orchestrator import (
    FakePorts,
    _a,
    _reply,
    _request,
)
from tests.nodes.node_delegated_code_edit_orchestrator.test_reference_decision import (
    _RECORD,
)
from tests.unit.cli.test_cli_code_edit import _git, _tree

pytestmark = pytest.mark.unit


def test_actual_workspace_and_record_binding(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    request = _request(workspace_root=str(root))
    index = root / ".git" / "index"
    before = index.read_bytes()
    job = current_binding(request)
    proof = _RECORD.model_copy(update={"binding": job})
    key = proof_id(proof)
    proof = proof.model_copy(update={"reference_id": key})
    request = request.model_copy(update={"reference_id": key})
    directory = tmp_path / "reference-checks"
    directory.mkdir()
    record = directory / f"{key}.json"
    record.write_text(proof.model_dump_json())
    current, stored = read_reference(request, state_root=tmp_path)
    assert reference_precheck(key, current, stored) == "passed"
    for change in (
        {"task": "Different question"},
        {"writable_globs": ("**",)},
        {"file_list": ("src/m.py",)},
    ):
        changed = request.model_copy(update=change)
        assert (
            reference_precheck(key, *read_reference(changed, state_root=tmp_path))
            == "binding_mismatch"
        )
    (root / "src/new.py").write_text("pass\n")
    assert (
        reference_precheck(key, *read_reference(request, state_root=tmp_path))
        == "binding_mismatch"
    )
    assert index.read_bytes() == before
    record.write_text(proof.model_copy(update={"passed": 22}).model_dump_json())
    assert read_reference(request, state_root=tmp_path) == (None, None)


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("green", "passed"),
        ("missing", "missing_proof"),
        ("red", "checks_failed"),
        ("other_base", "binding_mismatch"),
        ("other_frame", "binding_mismatch"),
        ("other_question", "binding_mismatch"),
        ("other_writable", "binding_mismatch"),
        ("other_file_list", "binding_mismatch"),
        ("rewritten", "missing_proof"),
        ("unreadable", "missing_proof"),
    ],
)
def test_question_needs_green_record(tmp_path: Path, case: str, expected: str) -> None:
    """Only a green record of exactly this job lets the stand-in model be called."""
    root = _tree(tmp_path)
    request = _request(workspace_root=str(root), max_turns=1)
    red = {"rc": 1, "failed": 1} if case in ("red", "rewritten") else {}
    proof = _RECORD.model_copy(update={"binding": current_binding(request), **red})
    key = proof_id(proof)
    proof = proof.model_copy(update={"reference_id": key})
    record = tmp_path / "reference-checks" / f"{key}.json"
    record.parent.mkdir()
    if case != "missing":
        record.write_text(proof.model_dump_json())
    request = request.model_copy(update={"reference_id": key})
    if case == "rewritten":
        green = proof.model_copy(update={"rc": 0, "failed": 0})
        record.write_text(green.model_dump_json())
    elif case == "unreadable":
        record.write_text("not a record")
    elif case == "other_base":
        _git(root, "commit", "-q", "--allow-empty", "-m", "move the base")
    elif case == "other_frame":
        (root / "src/new.py").write_text("pass\n")
    elif case == "other_question":
        request = request.model_copy(update={"task": "a different question"})
    elif case == "other_writable":
        request = request.model_copy(update={"writable_globs": ("**",)})
    elif case == "other_file_list":
        request = request.model_copy(update={"file_list": ("src/m.py",)})
    ports = FakePorts([_reply(1, _a("finish"))])

    HandlerDelegatedCodeEditOrchestrator(
        ports, reference_reader=partial(read_reference, state_root=tmp_path)
    ).run(request)

    assert ports.delegate_turns == ([1] if case == "green" else [])
    assert ports.receipts[request.correlation_id]["precheck"] == expected
