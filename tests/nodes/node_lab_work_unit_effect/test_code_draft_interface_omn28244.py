# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28244 AC7 -- the lab work runner hands a draft's code interface to the edit loop.

The loop sizes and splits a job only when its request declares a code interface, so a caller that drops the
declaration leaves every job whole.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.models.model_delegated_code_edit import ModelDeclaredCheck
from omnimarket.nodes.node_lab_work_unit_effect import ModelLabWorkUnitRequest
from omnimarket.nodes.node_lab_work_unit_effect.models import ModelLabCodeDraft
from omnimarket.nodes.node_lab_work_unit_effect.protocols import (
    LocalShellLabWorkExecutor,
)

pytestmark = pytest.mark.unit

INTERFACE = {
    "model": "local-heavy-reasoning",
    "names": [
        {
            "name": name,
            "signature": f"def {name}() -> int:",
            "requirement": "Return one.",
            "node_kind": "compute",
            "path": "answer.py",
        }
        for name in ("first", "second")
    ],
}


def _sent_request(tmp_path: Path, **draft_fields: object) -> dict[str, object]:
    """The loop request file the runner writes for one draft unit."""
    draft = ModelLabCodeDraft.model_validate(
        {
            "task": "write answer.py",
            "writable_globs": ("answer.py",),
            "checks": (ModelDeclaredCheck(name="syntax", argv=("python3", "-V")),),
            "max_turns": 3,
            "backend_id": "local-coder",
            "max_diff_bytes": 1000,
            **draft_fields,
        }
    )
    unit = ModelLabWorkUnitRequest(
        work_unit_id="lw-draft-0001",
        target_host="host-a",
        repo="OmniNode-ai/demo",
        commit_sha="a" * 40,
        argv=["onex", "code-edit", "run"],
        kind="code_draft",
        lane="lane-1",
        code_draft=draft,
    )
    runner = LocalShellLabWorkExecutor(work_root=tmp_path, url_base=str(tmp_path))
    argv = runner._draft_argv(unit, tmp_path / "tree", tmp_path / "state")
    sent: dict[str, object] = json.loads(
        Path(argv[argv.index("--request") + 1]).read_text(encoding="utf-8")
    )
    return sent


def test_the_loop_request_carries_the_drafts_code_interface(tmp_path: Path) -> None:
    sent = _sent_request(tmp_path, code_interface=INTERFACE)

    interface = sent["code_interface"]
    assert isinstance(interface, dict)
    assert interface["model"] == "local-heavy-reasoning"
    assert [item["name"] for item in interface["names"]] == ["first", "second"]


def test_a_draft_without_an_interface_sends_none(tmp_path: Path) -> None:
    assert "code_interface" not in _sent_request(tmp_path)
