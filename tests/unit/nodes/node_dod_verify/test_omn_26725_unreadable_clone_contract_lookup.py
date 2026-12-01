# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-26725 — a product clone git cannot read still has its contract found.

The dev runtime holds its product repositories as bind-mounted build trees.
``/app/omnibase_infra`` carries a ``.git`` file pointing at a worktree
directory of the host, which the container does not mount, so every ``git``
call in it fails. ``contract_repositories`` skipped such a clone, no repository
was found to carry ``contracts/<ticket>.yaml``, and the hosted Done gate read
``CONTRACT_MISSING`` for a ticket whose contract is merged (the gate's
``total_checks=1, failed_count=1`` refusal on dev).

The world is the repo-first suite's: a registry root, plus a clone whose
``.git`` file points nowhere. The merged PR, its contract and its check run
come from GitHub (``gh pr list`` and the gateway), as in the runtime.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.enums.enum_dod_contract_source import EnumDodContractSource
from omnimarket.enums.enum_dod_verify_execution_audience import (
    EnumDodVerifyExecutionAudience,
)
from omnimarket.nodes.node_dod_verify.handlers import (
    handler_dod_evidence_github_effect as hd_mod,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)
from tests.unit.nodes.node_dod_verify.omn_20886_repo_world import (
    CHECK,
    World,
    contract,
)

pytestmark = pytest.mark.unit

_AUDIENCE = EnumDodVerifyExecutionAudience.LOCAL_DONE_GATE
_TICKET = "OMN-90260"
_REPO = "OmniNode-ai/omnibase_infra"
_HEAD = "a" * 40
_MERGE = "b" * 40


def _unreadable_clone(world: World, name: str) -> None:
    """A product tree whose ``.git`` file names a worktree directory that is absent."""
    tree = world.registry / name
    tree.mkdir()
    (tree / ".git").write_text("gitdir: /nonexistent/host/worktrees/" + name + "\n")
    (tree / "pyproject.toml").write_text("[project]\nname = 'x'\n")


def _github_holds_merged_pr(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    *,
    carries_contract: bool,
    gh_listing: object,
) -> list[list[str]]:
    world.github_prs["omnibase_infra#77"] = {
        "repo": "omnibase_infra",
        "number": 77,
        "title": f"fix({_TICKET}): the behaviour",
        "head_ref": "omn-90260-the-behaviour",
        "head_sha": _HEAD,
        "merge_sha": _MERGE,
        "merged_at": "2026-12-01T00:00:00Z",
        "base": "dev",
    }
    if carries_contract:
        world.repo_files[(_REPO, _MERGE, f"contracts/{_TICKET}.yaml")] = contract(
            _TICKET, "dod-held-on-github", ["AC1"]
        )
    world.check_runs[(_REPO, _HEAD)] = [
        {
            "id": 1,
            "name": CHECK,
            "app_slug": "github-actions",
            "status": "completed",
            "conclusion": "success",
        }
    ]
    asked: list[list[str]] = []
    original = hd_mod._gh_json

    def gh(argv: list[str], timeout_s: int) -> tuple[object | None, str]:
        if argv[:3] == ["gh", "pr", "list"]:
            asked.append(argv)
            return gh_listing, "" if gh_listing is not None else "HTTP 502"
        return original(argv, timeout_s)

    monkeypatch.setattr(hd_mod, "_gh_json", gh)
    return asked


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    built = World(tmp_path)
    _unreadable_clone(built, "omnibase_infra")
    built.install(monkeypatch)
    return built


def test_contract_of_an_unreadable_clone_is_found_through_github(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = _github_holds_merged_pr(
        world,
        monkeypatch,
        carries_contract=True,
        gh_listing=[
            {
                "number": 77,
                "title": f"fix({_TICKET}): the behaviour",
                "headRefName": "omn-90260-the-behaviour",
            }
        ],
    )

    collector = EvidenceCollector()
    results = collector.collect(_TICKET, execution_audience=_AUDIENCE)

    assert [r.evidence_id for r in results] == ["dod-held-on-github"]
    subject = collector.contract_subject
    assert subject is not None
    assert subject.source is EnumDodContractSource.PRODUCT_REPOSITORY
    assert subject.repository == _REPO
    assert subject.commit_sha == _MERGE
    assert [argv[argv.index("--repo") + 1] for argv in asked] == [_REPO]


def test_an_unreadable_clone_whose_merged_pr_carries_no_contract_governs_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _github_holds_merged_pr(
        world,
        monkeypatch,
        carries_contract=False,
        gh_listing=[
            {
                "number": 77,
                "title": f"fix({_TICKET}): the behaviour",
                "headRefName": "omn-90260-the-behaviour",
            }
        ],
    )

    results = EvidenceCollector().collect(_TICKET, execution_audience=_AUDIENCE)

    assert [r.evidence_id for r in results] == ["contract"]
    assert "CONTRACT_MISSING" in (results[0].message or "")


def test_an_unreadable_clone_whose_github_listing_fails_refuses_by_name(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _github_holds_merged_pr(world, monkeypatch, carries_contract=True, gh_listing=None)

    results = EvidenceCollector().collect(_TICKET, execution_audience=_AUDIENCE)

    assert [r.evidence_id for r in results] == ["contract"]
    message = results[0].message or ""
    assert "CONTRACT_MISSING" not in message
    assert "omnibase_infra" in message


def test_a_tree_with_no_git_directory_whose_github_listing_fails_is_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A directory that is no clone and that GitHub does not list refuses nothing."""
    world = World(tmp_path)
    bare = world.registry / "not_a_repository"
    bare.mkdir()
    (bare / "pyproject.toml").write_text("[project]\nname = 'x'\n")
    world.install(monkeypatch)
    asked = _github_holds_merged_pr(
        world, monkeypatch, carries_contract=True, gh_listing=None
    )

    results = EvidenceCollector().collect(_TICKET, execution_audience=_AUDIENCE)

    assert [r.evidence_id for r in results] == ["contract"]
    assert "CONTRACT_MISSING" in (results[0].message or "")
    assert [argv[argv.index("--repo") + 1] for argv in asked] == [
        "OmniNode-ai/not_a_repository"
    ]
