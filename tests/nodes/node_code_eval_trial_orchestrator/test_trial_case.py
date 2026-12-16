# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Historical controls without network, live models or a full-history checkout."""

from __future__ import annotations

import io
import json
import subprocess
import tarfile
from pathlib import Path

import pytest

from omnimarket.nodes.node_code_eval_trial_orchestrator.orchestration import (
    trial_case as cases,
)
from omnimarket.nodes.node_code_eval_trial_orchestrator.orchestration import (
    trial_case_score as scoring,
)

pytestmark = pytest.mark.unit

_BASE = "7b8f67d0b3779b30fcfb4e67107d95bf54a6f382"
_SOURCE = "# source\n# approved\nfresh = g_age <= request.freshness_max_age_s\n"
_ACCEPTED = _SOURCE.replace(
    "request.freshness_max_age_s", "definition.reading_max_age_s"
)
_PATH = "src/omnimarket/nodes/node_floor_emission_compute/handlers"


@pytest.fixture
def case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> cases.TrialCase:
    def read(root: Path, *args: str) -> bytes:
        assert root == tmp_path
        assert args[:2] == ("--no-replace-objects", "--no-lazy-fetch")
        if "rev-parse" in args:
            return _BASE.encode()
        if "ls-tree" in args:
            assert args[-1] == f"{_BASE}:{_PATH}"
            return b"first.py\nsecond.py"
        if args[-1].endswith("/contract.yaml"):
            return b"node_type: compute"
        if args[-1].endswith("/model_floor_17a.py"):
            return b"class ModelPieceDef: pass"
        if args[-1].endswith("/first.py"):
            return b"# unchanged\n"
        assert args[-1].endswith("/second.py")
        return (_SOURCE if args[-1].startswith(_BASE) else _ACCEPTED).encode()

    monkeypatch.setattr(cases, "_git", read)
    return cases.historical_case(tmp_path)


def test_parent_only_scope_and_scorer_only_answer(case: cases.TrialCase) -> None:
    assert case.writable_globs == (f"{_PATH}/*.py",)
    assert case.criterion.startswith("OMN-22703/AC2@")
    visible = str((case.task, case.source_files, case.writable_globs))
    for hint in (*case.forbidden, "second.py", "definition.reading_max_age_s"):
        assert hint not in visible
    assert "request.freshness_max_age_s" in visible
    positive = case.fixture_reply(True, "first")
    assert positive != case.fixture_reply(True, "second")
    assert f"+++ b/{_PATH}/second.py" in case.diff(positive)
    assert not case.diff(case.fixture_reply(False, "unchanged"))


@pytest.mark.parametrize(
    "payload",
    [
        "not json",
        "[]",
        '{"old":"x", "old":"fresh", "new":"fresh", "note":""}',
        '{"old":"", "new":"x", "note":""}',
        '{"old":"#", "new":"", "note":""}',
        '{"old":"fresh", "new":"?", "note":""}',
        '{"old":"fresh", "new":"fresh", "note":"", "path":"other"}',
        '{"old":"fresh", "new":"new", "note":1}',
    ],
)
def test_invalid_never_runs(case: cases.TrialCase, payload: str) -> None:
    assert case.score(payload) == scoring.TrialVerdict(False, "invalid_reply", 0, 0)
    assert not case.diff(payload)


def test_reject_unreviewed_code_but_allow_reversed_comparison(
    case: cases.TrialCase,
) -> None:
    reply = json.loads(case.fixture_reply(True, "one"))
    reply["new"] = "fresh = definition.reading_max_age_s >= g_age\n"
    assert case.diff(json.dumps(reply))
    reply["new"] += "unreviewed_call()\n"
    assert not case.diff(json.dumps(reply))
    assert case.score(json.dumps(reply)).reason == "unsupported_edit"


@pytest.mark.parametrize(
    ("before", "after", "allowed"),
    [
        ("FIX = 'a'", "FIX = 'b'", True),
        ("FIX = 'a'", "FIX = f'{side_effect()}'", False),
        (
            "if item.state == 'done': return 'done'",
            "if item.state in ('done','integrating'): return item.state",
            True,
        ),
        (
            "if item.state == 'done': return 'done'",
            "if item.state == 'done': return item.state()",
            False,
        ),
        ("return 1", "return 2", False),
    ],
)
def test_pure_edit_boundary(before: str, after: str, allowed: bool) -> None:
    header = "# coding: utf-8\n# source\ndef _occupied_cause(item):\n    "
    assert scoring.reviewed_edit(header + before, header + after) is allowed


@pytest.mark.parametrize("skipped", [0, 1])
def test_judge_isolated_and_refuses_incomplete_evidence(
    case: cases.TrialCase,
    monkeypatch: pytest.MonkeyPatch,
    skipped: int,
) -> None:
    def read(_repo: Path, *args: str, timeout: int = 0) -> bytes:
        if "archive" not in args:
            assert args[-1].endswith(case.check_file)
            return b"held"
        assert _BASE in args
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w") as tar:
            for name in (case.check_file, f"{_PATH}/second.py"):
                tar.addfile(tarfile.TarInfo(name))
        return data.getvalue()

    directories: list[Path] = []

    def run(
        cmd: list[str], *, cwd: Path, env: dict[str, str], **kwargs: object
    ) -> subprocess.CompletedProcess[bytes]:
        assert cmd[:4] == ["uv", "run", "--offline", "--no-sync"]
        assert "pytest" in cmd
        assert "PRIVATE_TOKEN" not in env
        assert Path(env["HOME"]) == cwd
        assert Path(env["UV_CACHE_DIR"]).parent == cwd
        assert (cwd / case.check_file).read_bytes() == b"held"
        assert (cwd / _PATH / "second.py").read_text() == _ACCEPTED
        assert not (cwd / ".git").exists()
        directories.append(cwd)
        report = Path(cmd[-1].split("=", 1)[1])
        report.write_text(
            f'<testsuites><testsuite tests="21" failures="0" errors="0" skipped="{skipped}"/></testsuites>'
        )
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setenv("PRIVATE_TOKEN", "local-only")
    monkeypatch.setattr(scoring, "_git", read)
    monkeypatch.setattr(subprocess, "run", run)
    reply = case.fixture_reply(True, "isolated")
    if skipped:
        with pytest.raises(RuntimeError, match="incomplete"):
            case.score(reply)
    else:
        assert case.score(reply) == scoring.TrialVerdict(True, "passed", 21, 0)
    assert len(directories) == 1
    assert not directories[0].exists()
