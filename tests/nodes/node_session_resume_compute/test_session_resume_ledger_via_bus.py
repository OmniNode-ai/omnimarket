# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Session recovery reads its ledger rows from the rows loader over the bus, never from a file."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.ledger_rows_unreadable_error import LedgerRowsUnreadableError
from omnimarket.nodes.node_session_resume_compute import HandlerSessionResume
from omnimarket.nodes.node_session_resume_compute.handlers import dangling
from omnimarket.nodes.node_session_resume_compute.handlers import (
    handler_session_resume as module,
)
from omnimarket.nodes.node_session_resume_compute.models.model_session_resume import (
    ModelSessionResumeRequest,
)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
FIXTURES = REPO / "tests" / "fixtures"
FIXTURE_ROWS = FIXTURES / "session_recovery" / "work_ledger_rows.md"


def _request(tmp_path: Path, **fields: Any) -> ModelSessionResumeRequest:
    roots = tmp_path / "roots"
    (roots / "team_identity").mkdir(parents=True)
    shutil.copyfile(
        FIXTURES / "team_identity" / "valid.yaml",
        roots / "team_identity" / "overlay.yaml",
    )
    return ModelSessionResumeRequest.model_validate(
        {
            "operation": "dangling",
            "identity_claims": [
                {"source": "github_auth", "value": "fixture-operator-gh"}
            ],
            "overlay_roots": [str(roots)],
            "since": "2026-10-29T00:00:00Z",
            "t0": "2026-10-29T09:00:00Z",
            "now": "2026-10-29T10:00:00Z",
            **fields,
        }
    )


def test_no_ledger_file_is_read_when_the_bus_answers(tmp_path: Path) -> None:
    rows = FIXTURE_ROWS.read_text(encoding="utf-8").splitlines()
    asked: list[Any] = []

    def reader(since: Any) -> list[str]:
        asked.append(since)
        return rows

    absent = tmp_path / "absent" / "no-such-file.md"
    result = HandlerSessionResume(rows_reader=reader).handle(
        _request(tmp_path, ledger_path=str(absent))
    )
    assert result.status == "ok"
    assert {item.lane for item in result.dangling}
    assert len(asked) == 1
    assert not absent.exists()


def test_default_reader_runs_the_rows_loader_over_the_bus(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    argvs: list[list[str]] = []
    rows = FIXTURE_ROWS.read_text(encoding="utf-8")

    def fake_run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        argvs.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout=rows, stderr="")

    monkeypatch.setattr(
        "omnimarket.handlers.ledger_rows_via_node.subprocess.run", fake_run
    )
    result = HandlerSessionResume().handle(_request(tmp_path))
    assert result.status == "ok"
    assert len(argvs) == 1
    assert "omnimarket.nodes.node_ledger_rows_loader_effect" in argvs[0]
    assert argvs[0][argvs[0].index("--reader") + 1] == module.LEDGER_READER
    assert "--since" in argvs[0]


def test_an_unanswered_read_is_an_error_never_an_empty_ledger(tmp_path: Path) -> None:
    def unreadable(_since: Any) -> list[str]:
        raise LedgerRowsUnreadableError("the rows loader exited 69")

    result = HandlerSessionResume(rows_reader=unreadable).handle(_request(tmp_path))
    assert result.status == "error"
    assert "unreadable" in (result.reason or "")
    assert result.dangling == ()


def test_the_dangling_module_opens_no_file() -> None:
    assert not hasattr(dangling, "read_ledger")
    assert not hasattr(dangling, "LocalSessionFiles")
