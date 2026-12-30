# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract heal against real git (a bare origin, its clone, a PR branch conflicting on its contract) and the
terminal a pass reaches: completed when it ran, failed when no heal port resolves."""

from __future__ import annotations

import asyncio
import os
import subprocess
from collections.abc import Mapping
from importlib import resources
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_infra.runtime.contract_terminal_events import resolve_terminal_verdict

from omnimarket.handlers.scm.scm_contract_git import LocalCloneContractGit
from omnimarket.handlers.scm.scm_contract_merge_driver import ContractMergeDriver
from omnimarket.nodes.node_pr_landing_heal_effect.handlers.handler_pr_landing_heal import (
    ContractUnionHealPort,
    GuardedContractGit,
    HandlerPrLandingHeal,
)
from omnimarket.nodes.node_pr_landing_heal_effect.models.model_pr_landing_heal import (
    ModelHealState,
    ModelPrLandingHealRequest,
)
from omnimarket.nodes.node_pr_landing_heal_effect.runtime_pr_landing_heal import (
    NODE_PACKAGE,
    heal_container,
)
from tests.nodes.node_ticket_contract_merge_compute.test_golden_chain_ticket_contract_merge import (
    HEAD as BASE_TEXT,
)
from tests.nodes.node_ticket_contract_merge_compute.test_golden_chain_ticket_contract_merge import (
    side,
)

pytestmark = pytest.mark.unit

LIMITS = {"read_timeout_s": 60, "commit_timeout_s": 60, "push_timeout_s": 60}


def union_port(root: Path) -> ContractUnionHealPort:
    return ContractUnionHealPort(
        LocalCloneContractGit(root, **LIMITS), ContractMergeDriver(timeout_s=60.0)
    )


def node(root: Path) -> HandlerPrLandingHeal:
    return HandlerPrLandingHeal(asyncio.run(heal_container(root)))


CONTRACT = "contracts/OMN-1.yaml"


def scrub_git_location_env(env: Mapping[str, str]) -> dict[str, str]:
    return {
        k: v
        for k, v in env.items()
        if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")
    }


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()


def commit(work: Path, path: str, text: str) -> str:
    target = work / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    git(work, "add", path)
    git(work, "commit", "--quiet", "-m", path)
    return git(work, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, str]:
    """``(repos_root, work clone, PR head)``: the PR and its base both changed one contract."""
    for key in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{key}_NAME", "t")
        monkeypatch.setenv(f"GIT_{key}_EMAIL", "t@example.invalid")
    origin, work, root = tmp_path / "origin.git", tmp_path / "work", tmp_path / "root"
    git(tmp_path, "init", "--quiet", "--bare", "--initial-branch=dev", str(origin))
    git(tmp_path, "clone", "--quiet", str(origin), str(work))
    git(work, "checkout", "--quiet", "-B", "dev")
    commit(work, CONTRACT, BASE_TEXT)
    git(work, "push", "--quiet", "origin", "dev")
    git(work, "checkout", "--quiet", "-b", "pr")
    head = commit(work, CONTRACT, side(("pr", "AC2")))
    git(work, "push", "--quiet", "origin", "pr")
    git(work, "checkout", "--quiet", "dev")
    commit(work, CONTRACT, side(("dev", "AC3")))
    git(work, "push", "--quiet", "origin", "dev")
    root.mkdir()
    git(root, "clone", "--quiet", str(origin), "repo")
    return root, work, head


def test_cheal_real_git_heal_pushes_the_union_to_the_pr_branch(
    repo: tuple[Path, Path, str],
) -> None:
    root, work, head = repo
    port = union_port(root)
    outcome, detail = port.heal("repo#1", "pr", head, "dev")
    assert outcome == "healed", detail
    git(work, "fetch", "--quiet", "origin")
    pushed = git(work, "show", f"origin/pr:{CONTRACT}")
    assert "dod-pr" in pushed
    assert "dod-dev" in pushed
    assert git(work, "rev-parse", "origin/pr^1") == head
    assert git(root / "repo", "worktree", "list").count("\n") == 0


def test_cheal_real_git_heal_refuses_a_head_that_moved(
    repo: tuple[Path, Path, str],
) -> None:
    root, work, head = repo
    git(work, "checkout", "--quiet", "pr")
    moved = commit(work, "src/x.py", "x = 1\n")
    git(work, "push", "--quiet", "origin", "pr")
    outcome, _ = union_port(root).heal("repo#1", "pr", head, "dev")
    assert outcome == "head-moved"
    git(work, "fetch", "--quiet", "origin")
    assert git(work, "rev-parse", "origin/pr") == moved


def guarded_port(root: Path, **hooks: Any) -> ContractUnionHealPort:
    return ContractUnionHealPort(
        GuardedContractGit(
            root,
            **LIMITS,
            **{
                "before_push": lambda _subject, _head: "",
                "after_push": lambda _subject, _old, _new: "",
                **hooks,
            },
        ),
        ContractMergeDriver(timeout_s=60.0),
    )


def test_cheal_head_that_moves_during_the_commit_is_read_again_before_the_push(
    repo: tuple[Path, Path, str],
) -> None:
    root, work, head = repo
    moved: list[str] = []

    def move_then_allow(_subject: str, _head: str) -> str:
        return ""

    git(work, "checkout", "--quiet", "pr")
    hook = root / "repo" / ".git" / "hooks" / "pre-commit"
    hook.write_text(
        "#!/bin/sh\n"
        f"cd {work} && env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE -u GIT_COMMON_DIR "
        "git commit --quiet --allow-empty -m later && "
        "env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE -u GIT_COMMON_DIR git push --quiet origin pr\n",
        encoding="utf-8",
    )
    hook.chmod(0o755)
    outcome, detail = guarded_port(root, before_push=move_then_allow).heal(
        "repo#1", "pr", head, "dev"
    )
    moved.append(git(work, "rev-parse", "HEAD"))
    assert outcome == "head-moved", detail
    git(work, "fetch", "--quiet", "origin")
    assert git(work, "rev-parse", "origin/pr") == moved[0]


def test_cheal_refusal_read_right_before_the_push_pushes_nothing(
    repo: tuple[Path, Path, str],
) -> None:
    root, work, head = repo
    asked: list[tuple[str, str]] = []

    def refuse(subject: str, at: str) -> str:
        asked.append((subject, at))
        return "a ledger HOLD names it"

    outcome, detail = guarded_port(root, before_push=refuse).heal(
        "repo#1", "pr", head, "dev"
    )
    assert (outcome, detail) == ("held", "a ledger HOLD names it")
    assert asked == [("repo#1", head)]
    git(work, "fetch", "--quiet", "origin")
    assert git(work, "rev-parse", "origin/pr") == head


def test_cheal_a_push_reports_the_old_and_the_new_head(
    repo: tuple[Path, Path, str],
) -> None:
    root, work, head = repo
    told: list[tuple[str, str, str]] = []

    def note(subject: str, old: str, new: str) -> str:
        told.append((subject, old, new))
        return "; noted"

    outcome, detail = guarded_port(root, after_push=note).heal(
        "repo#1", "pr", head, "dev"
    )
    git(work, "fetch", "--quiet", "origin")
    assert outcome == "healed"
    new = git(work, "rev-parse", "origin/pr")
    assert detail.endswith(f"{head} to {new}; noted")
    assert told == [("repo#1", head, new)]


def test_cheal_branch_rewound_during_the_commit_is_not_pushed_back(
    repo: tuple[Path, Path, str],
) -> None:
    """A plain push would fast-forward a rewound branch and bring the removed commit back."""
    root, work, head = repo
    before = git(work, "rev-parse", f"{head}^")
    hook = root / "repo" / ".git" / "hooks" / "pre-commit"
    hook.write_text(
        "#!/bin/sh\n"
        f"cd {work} && env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE -u GIT_COMMON_DIR "
        f"git push --quiet --force origin {before}:refs/heads/pr\n",
        encoding="utf-8",
    )
    hook.chmod(0o755)
    outcome, detail = guarded_port(root).heal("repo#1", "pr", head, "dev")
    assert outcome == "head-moved", detail
    git(work, "fetch", "--quiet", "origin")
    assert git(work, "rev-parse", "origin/pr") == before


def test_cheal_container_with_both_hooks_asks_before_it_pushes(
    repo: tuple[Path, Path, str],
) -> None:
    root, work, head = repo
    container = asyncio.run(
        heal_container(
            root,
            before_push=lambda _subject, _head: "a ledger HOLD names it",
            after_push=lambda _subject, _old, _new: "",
        )
    )
    result = HandlerPrLandingHeal(container).handle(
        ModelPrLandingHealRequest(
            operation="contract_heal",
            tick=16465,
            targets={"repo#1": head},
            head_refs={"repo#1": "pr"},
            bases={"repo#1": "dev"},
        )
    )
    assert [o.outcome for o in result.outcomes] == ["held"]
    git(work, "fetch", "--quiet", "origin")
    assert git(work, "rev-parse", "origin/pr") == head


def test_cheal_real_git_heal_without_a_clone_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="no canonical clone"):
        LocalCloneContractGit(tmp_path, **LIMITS).conflicts(
            "repo#1", "pr", "a" * 40, "dev"
        )


def test_cheal_node_wired_by_its_entrypoint_performs_the_heal(
    repo: tuple[Path, Path, str],
) -> None:
    root, _, head = repo
    result = node(root).handle(
        ModelPrLandingHealRequest(
            operation="contract_heal",
            tick=16465,
            targets={"repo#1": head},
            head_refs={"repo#1": "pr"},
            bases={"repo#1": "dev"},
        )
    )
    assert [(o.kind, o.outcome) for o in result.outcomes] == [
        ("contract_heal", "healed")
    ]
    assert result.state.memo == {}


def test_cheal_returned_state_holds_the_backoff_for_the_next_pass(
    tmp_path: Path,
) -> None:
    request = ModelPrLandingHealRequest(
        operation="contract_heal",
        tick=16465,
        targets={"repo#1": "a" * 40},
    )
    first = node(tmp_path).handle(request)
    assert first.outcomes[0].outcome == "error"
    again = node(tmp_path).handle(
        request.model_copy(update={"tick": 16466, "state": first.state})
    )
    assert again.outcomes == ()


def contract() -> dict[str, object]:
    text = resources.files(NODE_PACKAGE).joinpath("contract.yaml").read_text("utf-8")
    loaded: dict[str, object] = yaml.safe_load(text)
    return loaded


def pass_request(targets: dict[str, str]) -> ModelPrLandingHealRequest:
    return ModelPrLandingHealRequest(
        operation="contract_heal", tick=7, targets=targets, state=ModelHealState()
    )


def test_cheal_pass_without_a_heal_port_reaches_the_failed_terminal() -> None:
    req = pass_request({"repo#1": "a" * 40})
    result = HandlerPrLandingHeal(ModelONEXContainer()).handle(req)
    assert result.terminal_failure_cause is not None
    assert result.terminal_failure_cause.startswith("heal port unresolved")
    assert result.outcomes == ()
    assert result.state == req.state
    assert resolve_terminal_verdict(result) is False
    dispatch = contract()["runtime_dispatch"]
    assert isinstance(dispatch, dict)
    assert (
        dispatch["terminal_events"]["failure"]
        == "onex.evt.omnimarket.pr-landing-heal-failed.v1"
    )


def test_cheal_pass_that_ran_reaches_the_completed_terminal(tmp_path: Path) -> None:
    handler = HandlerPrLandingHeal(asyncio.run(heal_container(tmp_path)))
    result = handler.handle(pass_request({}))
    assert result.terminal_failure_cause is None
    assert resolve_terminal_verdict(result) is None
    assert (
        contract()["terminal_event"]
        == "onex.evt.omnimarket.pr-landing-heal-completed.v1"
    )
