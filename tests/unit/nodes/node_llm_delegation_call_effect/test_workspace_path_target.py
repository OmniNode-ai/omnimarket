# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A session may run in a caller-named workspace, validated per request (OMN-26221)."""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from omnimarket.models.delegation.model_delegation_target import (
    ModelDelegationTargetRequest,
    ModelDelegationTargetResult,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_delegation_target import (
    HandlerDelegationTarget,
)

pytestmark = pytest.mark.unit


def request(**updates: object) -> ModelDelegationTargetRequest:
    values: dict[str, object] = {
        "request_id": str(uuid4()),
        "target": "claude-code",
        "brief": "Return the answer.",
        "call_site": "lab_job",
    }
    values.update(updates)
    return ModelDelegationTargetRequest.model_validate(values)


def handler(tmp_path: Path, roots: list[str]) -> HandlerDelegationTarget:
    config = {
        "allowed_owners": ["OmniNode-ai"],
        "repository_root": str(tmp_path / "clones"),
        "work_root": str(tmp_path / "work"),
        "call_sites": {
            "lab_job": {
                "targets": ["claude-code", "codex"],
                "timeout_seconds": 30,
                "allowed_workspace_roots": roots,
                "agents": {"claude-code": {"model": "m"}},
            }
        },
    }
    return HandlerDelegationTarget(event_bus=None, config=config)


def fake_claude(directory: Path) -> None:
    binary = directory / "claude"
    binary.write_text(
        "#!/bin/sh\ncat >/dev/null\n"
        'printf \'{"type":"result","result":"ran in %s","session_id":"s1"}\' "$(pwd -P)"\n'
    )
    binary.chmod(binary.stat().st_mode | stat.S_IEXEC)


def test_workspace_path_excludes_repo_and_commit() -> None:
    with pytest.raises(ValidationError, match="workspace_path excludes repo"):
        request(
            workspace_path="/tmp/x", repo="OmniNode-ai/omnimarket", commit_sha="a" * 40
        )


def test_session_needs_a_workspace_or_a_checkout() -> None:
    with pytest.raises(ValidationError, match="or a workspace_path"):
        request()


@pytest.mark.parametrize("kind", ["outside", "root_itself", "escape", "missing"])
async def test_workspace_outside_allowed_roots_is_refused(
    tmp_path: Path, kind: str
) -> None:
    root = tmp_path / "trees"
    root.mkdir()
    (tmp_path / "other").mkdir()
    (root / "link").symlink_to(tmp_path / "other")
    path = {
        "outside": str(tmp_path / "other"),
        "root_itself": str(root),
        "escape": str(root / "link"),
        "missing": str(root / "absent"),
    }[kind]
    with pytest.raises(ValueError, match="workspace refused"):
        await handler(tmp_path, [str(root)]).handle(request(workspace_path=path))
    assert not (tmp_path / "work").exists()


async def test_no_declared_roots_refuses_every_workspace(tmp_path: Path) -> None:
    tree = tmp_path / "trees" / "t"
    tree.mkdir(parents=True)
    with pytest.raises(ValueError, match="workspace refused"):
        await handler(tmp_path, []).handle(request(workspace_path=str(tree)))


async def test_validated_workspace_is_the_session_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "trees"
    tree = root / "ticket" / "repo"
    tree.mkdir(parents=True)
    fake_claude(tmp_path)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    result = await handler(tmp_path, [str(root)]).handle(
        request(workspace_path=str(tree))
    )
    assert result.status == "completed"
    assert result.worktree == str(tree.resolve())
    assert str(tree.resolve()) in result.content
    assert result.commit_sha is None


async def test_git_backed_redelivery_replays_a_pre_upgrade_receipt(
    tmp_path: Path,
) -> None:
    value = request(repo="OmniNode-ai/omnimarket", commit_sha="b" * 40)
    # Receipts saved before workspace_path existed were hashed from the request
    # JSON without it, so an unchanged git-backed redelivery must replay them.
    digest = hashlib.sha256(
        value.model_dump_json(exclude={"workspace_path"}).encode()
    ).hexdigest()
    run_root = tmp_path / "work" / str(value.request_id)
    run_root.mkdir(parents=True)
    (run_root / "receipt.json").write_text(
        ModelDelegationTargetResult(
            request_id=value.request_id,
            target="claude-code",
            status="completed",
            content="done before the upgrade",
            exit_code=0,
            session_id="s-old",
            worktree=str(run_root / "worktree"),
            commit_sha=value.commit_sha,
            head_sha=value.commit_sha,
            output_path=str(run_root / "output.jsonl"),
            receipt_path=str(run_root / "receipt.json"),
            duration_seconds=1.25,
            request_digest=digest,
        ).model_dump_json()
    )
    saved = ModelDelegationTargetResult.model_validate_json(
        (run_root / "receipt.json").read_text()
    )
    assert await handler(tmp_path, []).handle(value) == saved
    with pytest.raises(ValueError, match="different delegation"):
        await handler(tmp_path, []).handle(
            value.model_copy(update={"brief": "a different brief"})
        )


@pytest.mark.parametrize("target", ["model-call", "lab-agent"])
def test_model_targets_refuse_workspace_path(target: str) -> None:
    # Both model lanes skip the subprocess path entirely, so a workspace_path
    # on either would be silently ignored; the model must refuse it outright.
    with pytest.raises(
        ValidationError, match="workspace_path requires a subprocess agent session"
    ):
        request(target=target, workspace_path="/tmp/x")


async def test_workspace_redelivery_replays_and_refuses_a_changed_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The receipt digest covers workspace_path: the same request ID replays its
    # saved receipt for the same workspace and refuses a different one.
    root = tmp_path / "trees"
    first = root / "ticket" / "repo-a"
    second = root / "ticket" / "repo-b"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    fake_claude(tmp_path)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    value = request(workspace_path=str(first))
    done = await handler(tmp_path, [str(root)]).handle(value)
    assert done.status == "completed"
    assert await handler(tmp_path, [str(root)]).handle(value) == done
    with pytest.raises(ValueError, match="different delegation"):
        await handler(tmp_path, [str(root)]).handle(
            value.model_copy(update={"workspace_path": str(second)})
        )
