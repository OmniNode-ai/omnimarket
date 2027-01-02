# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A change that runs owes evidence of its own before the push (OMN-28359).

The hosted gate refuses a pull request whose cited contract is carried unchanged
from the merge base: it binds no evidence of its own. The push check passed
``refuse_carried=False``, so the same head left the machine and went red there.
It now refuses when the change touches a path that runs, and keeps the hosted
gate's exemption for a dependency-pin-only diff and a release cut.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_ticket_contract_prerequisite_effect.handlers.handler_ticket_contract_prerequisite import (
    HandlerTicketContractPrerequisite,
)
from omnimarket.nodes.node_ticket_contract_prerequisite_effect.models.model_ticket_contract_prerequisite_request import (
    ModelTicketContractPrerequisiteRequest,
)

pytestmark = pytest.mark.unit
TICKET = "OMN-28359"
TITLE = f"fix({TICKET}): change"
CONTRACT = f"contracts/{TICKET}.yaml"
CARRIED = "this pull request binds no evidence of its own"


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        env=scrub_git_location_env(env),
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout.strip()


def _contract(*extra_ids: str) -> str:
    unit = {
        "check_type": "test_passes",
        "check_value": "uv run pytest tests/test_x.py -q",
    }
    proof = {"check_type": "command", "check_value": "onex run-node node_x"}
    return yaml.safe_dump(
        {
            "ticket_id": TICKET,
            "requirements": [{"acceptance": [{"id": "AC1", "statement": "check"}]}],
            "dod_evidence": [
                {"id": "unit", "binds_ac": ["AC1"], "checks": [unit]},
                {
                    "id": "dod-integration-proof",
                    "execution_scope": "local_done_gate",
                    "checks": [proof],
                },
                *(
                    {"id": item, "binds_ac": ["AC1"], "checks": [unit]}
                    for item in extra_ids
                ),
            ],
        }
    )


def _pyproject(version: str) -> str:
    return f'[project]\nname = "x"\nversion = "{version}"\n'


def _write(repo: Path, files: dict[str, str]) -> None:
    for path, text in files.items():
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)


def _failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: dict[str, str]
) -> tuple[str, ...]:
    """dev already holds the ticket's contract; the pull request commits ``change``."""
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    _git(tmp_path, "init", "-q", "-b", "dev")
    _write(
        tmp_path,
        {
            CONTRACT: _contract(),
            "pyproject.toml": _pyproject("1.0.0"),
            "uv.lock": "old\n",
            "src/runs.py": "x = 1\n",
            "docker/tool/uv.lock": "old\n",
        },
    )
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    _git(tmp_path, "checkout", "-q", "-b", f"{TICKET}-work")
    _write(tmp_path, change)
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", TITLE)
    result = HandlerTicketContractPrerequisite().handle(
        ModelTicketContractPrerequisiteRequest(head="HEAD", base="dev", title=TITLE)
    )
    return result.failures


def test_push_check_refuses_carried_only_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    failures = _failures(tmp_path, monkeypatch, {"src/runs.py": "x = 2\n"})

    assert failures == (
        f"{CONTRACT}: every evidence item and acceptance criterion in {CONTRACT} is "
        "carried unchanged from the merge base's contract; "
        f"{CARRIED}",
    )


def test_a_running_change_with_its_own_evidence_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    change = {"src/runs.py": "x = 2\n", CONTRACT: _contract("dod-own")}

    assert _failures(tmp_path, monkeypatch, change) == ()


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"docs/change.md": "change\n"}, id="docs-only"),
        pytest.param(
            {"pyproject.toml": _pyproject("1.0.1"), "uv.lock": "new\n"},
            id="release-cut",
        ),
        pytest.param({"docker/tool/uv.lock": "new\n"}, id="pin-only-under-docker"),
    ],
)
def test_carried_evidence_stays_admitted_where_the_hosted_gate_exempts_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: dict[str, str]
) -> None:
    assert _failures(tmp_path, monkeypatch, change) == ()


def test_a_pin_diff_that_also_edits_running_code_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    change = {"docker/tool/uv.lock": "new\n", "src/runs.py": "x = 2\n"}

    failures = _failures(tmp_path, monkeypatch, change)

    assert len(failures) == 1
    assert CARRIED in failures[0]
