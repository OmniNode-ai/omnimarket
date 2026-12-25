# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A release cut's diff cannot carry a contract, so the prerequisite exempts it.

The receipt gate admits a bot release cut only while its diff against the merge
base is within the root pyproject.toml and uv.lock (OMN-25958: the cut writes no
CHANGELOG.md, so a cut carrying one is no longer exempt). A
contracts/OMN-*.yaml file added to the cut leaves that allowlist and fails the
gate, while this prerequisite refused the cut for carrying no contract. Each
test drives a real git repository, so the exemption reads the merge-base diff.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.nodes.node_dod_verify.services.contract_prerequisite import (
    missing_contract_message,
)
from omnimarket.nodes.node_ticket_contract_prerequisite_effect.handlers import (
    handler_ticket_contract_prerequisite as push,
)
from omnimarket.nodes.node_ticket_contract_prerequisite_effect.models.model_ticket_contract_prerequisite_request import (
    ModelTicketContractPrerequisiteRequest,
)
from omnimarket.nodes.node_ticket_contract_prerequisite_effect.models.model_ticket_contract_prerequisite_result import (
    ModelTicketContractPrerequisiteResult,
)

pytestmark = pytest.mark.unit
TICKET = "OMN-18595"
TITLE = f"chore: release omnimarket 0.4.313 ({TICKET})"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()


def _cut(repo: Path, files: dict[str, str]) -> str:
    """A repo whose dev branch holds pyproject.toml, and a branch adding `files`."""
    _git(repo, "init", "-q", "-b", "dev")
    (repo / "pyproject.toml").write_text("[project]\nversion = '0.4.313'\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "switch", "-q", "-c", "release")
    for name, body in files.items():
        target = repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body)
    _git(repo, "add", "-f", "-A")
    _git(repo, "commit", "-q", "-m", TITLE)
    return _git(repo, "rev-parse", "HEAD")


def _check(
    monkeypatch: pytest.MonkeyPatch, repo: Path, head: str, base: str = "dev"
) -> tuple[str, ...]:
    # The module's own git helper runs in the working directory, and a hook's
    # GIT_* location variables would override it.
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(repo)
    return push.check(head, base, TITLE)


def test_changelog_only_cut_needs_a_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OMN-25958 AC3: the gate no longer admits a cut that adds CHANGELOG.md."""
    head = _cut(tmp_path, {"CHANGELOG.md": "## v0.4.313 (2026-10-13)\n"})
    assert _check(monkeypatch, tmp_path, head) == (missing_contract_message(TICKET),)


def test_changelog_with_pins_cut_needs_a_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    head = _cut(
        tmp_path,
        {"CHANGELOG.md": "## v0.4.313 (2026-10-13)\n", "uv.lock": "version = 1\n"},
    )
    assert _check(monkeypatch, tmp_path, head) == (missing_contract_message(TICKET),)


def test_changelog_free_release_cut_needs_no_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OMN-25958 AC3: a cut that adds no CHANGELOG.md is still a release cut."""
    head = _cut(
        tmp_path,
        {
            "pyproject.toml": "[project]\nversion = '0.4.314'\n",
            "uv.lock": "version = 1\n",
        },
    )
    assert _check(monkeypatch, tmp_path, head) == ()


def test_version_bump_only_release_cut_needs_no_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    head = _cut(tmp_path, {"pyproject.toml": "[project]\nversion = '0.4.314'\n"})
    assert _check(monkeypatch, tmp_path, head) == ()


def test_changelog_free_cut_with_source_change_still_needs_a_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    head = _cut(
        tmp_path,
        {
            "pyproject.toml": "[project]\nversion = '0.4.314'\n",
            "src/pkg/mod.py": "x = 1\n",
        },
    )
    assert _check(monkeypatch, tmp_path, head) == (missing_contract_message(TICKET),)


def test_changelog_plus_source_change_still_needs_a_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    head = _cut(
        tmp_path,
        {"CHANGELOG.md": "## v0.4.313 (2026-10-13)\n", "src/pkg/mod.py": "x = 1\n"},
    )
    assert _check(monkeypatch, tmp_path, head) == (missing_contract_message(TICKET),)


def test_source_change_without_changelog_still_needs_a_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    head = _cut(tmp_path, {"src/pkg/mod.py": "x = 1\n"})
    assert _check(monkeypatch, tmp_path, head) == (missing_contract_message(TICKET),)


def test_pins_without_changelog_still_need_a_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    head = _cut(tmp_path, {"uv.lock": "version = 1\n"})
    assert _check(monkeypatch, tmp_path, head) == (missing_contract_message(TICKET),)


def test_nested_changelog_is_not_a_release_cut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    head = _cut(tmp_path, {"docs/CHANGELOG.md": "## v0.4.313 (2026-10-13)\n"})
    assert _check(monkeypatch, tmp_path, head) == (missing_contract_message(TICKET),)


def test_unreadable_base_keeps_the_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    head = _cut(tmp_path, {"CHANGELOG.md": "## v0.4.313 (2026-10-13)\n"})
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    # With no explicit title the commit subjects need the base; an unreadable base
    # turns that git error into a typed refusal rather than granting an exemption.
    # An explicit title keeps the contract refusal instead (test_missing_base.py).
    result = push.HandlerTicketContractPrerequisite().handle(
        ModelTicketContractPrerequisiteRequest(head=head, base="no-such-base")
    )
    assert not result.passed
    assert result.head_sha is None
    assert len(result.failures) == 1
    assert "ticket contract preflight could not read" in result.failures[0]
    assert "no-such-base" in result.failures[0]


# OMN-22524 AC13: what a release cut gets when its base is unreadable, absent or
# unfetchable, and what a runtime change still owes once the base is repaired.
BUMP = {"pyproject.toml": "[project]\nversion = '0.4.314'\n"}


def _worker(tmp_path: Path, files: dict[str, str]) -> Path:
    """A single-branch clone of the release branch, so origin/dev is absent."""
    origin = tmp_path / "origin"
    origin.mkdir()
    _cut(origin, files)
    worker = tmp_path / "worker"
    _git(
        tmp_path,
        "clone",
        "-q",
        "--single-branch",
        "-b",
        "release",
        str(origin),
        str(worker),
    )
    assert not _git(worker, "for-each-ref", "refs/remotes/origin/dev")
    return worker


def _handle(
    monkeypatch: pytest.MonkeyPatch, repo: Path, base: str
) -> ModelTicketContractPrerequisiteResult:
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(repo)
    return push.HandlerTicketContractPrerequisite().handle(
        ModelTicketContractPrerequisiteRequest(head="HEAD", base=base, title=TITLE)
    )


def test_unreadable_local_base_refuses_a_contractless_cut_normally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cut(tmp_path, BUMP)
    result = _handle(monkeypatch, tmp_path, "no-such-base")
    assert result.failures == (missing_contract_message(TICKET),)


def test_absent_remote_base_is_repaired_for_a_cut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = _worker(tmp_path, BUMP)
    result = _handle(monkeypatch, worker, "origin/dev")
    assert result.failures == ()
    assert _git(worker, "rev-parse", "origin/dev") == _git(
        tmp_path / "origin", "rev-parse", "dev"
    )


def test_failed_base_fetch_refuses_a_cut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = _worker(tmp_path, BUMP)
    _git(worker, "remote", "set-url", "origin", str(tmp_path / "unreachable"))
    result = _handle(monkeypatch, worker, "origin/dev")
    assert not result.passed
    assert len(result.failures) == 1
    assert "ticket contract preflight could not read" in result.failures[0]
    assert "'fetch'" in result.failures[0]


def test_runtime_change_on_a_repaired_base_needs_integration_proof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    contract = (
        f"ticket_id: {TICKET}\n"
        "requirements:\n"
        "  - acceptance:\n"
        "      - id: AC1\n"
        "dod_evidence:\n"
        "  - id: unit\n"
        "    binds_ac: [AC1]\n"
        "    checks:\n"
        "      - check_type: test_passes\n"
        "        check_value: uv run pytest tests/test_x.py -q\n"
    )
    worker = _worker(
        tmp_path,
        {**BUMP, "src/pkg/mod.py": "x = 1\n", f"contracts/{TICKET}.yaml": contract},
    )
    result = _handle(monkeypatch, worker, "origin/dev")
    assert len(result.failures) == 1
    assert "needs an integration proof" in result.failures[0]
    assert "src/pkg/mod.py" in result.failures[0]
