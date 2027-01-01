# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26666 AC6. Prepare a loop receipt in a local Git repository with no remote."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from omnibase_core.container import ModelONEXContainer
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env
from pydantic import ValidationError

from omnimarket.handlers.code_edit_worktree_diff import read_worktree_diff
from omnimarket.models.model_delegated_code_edit import (
    EnumCodeEditStatus,
    ModelCheckResult,
    ModelCodeEditResult,
    ModelDeclaredCheck,
    ModelDelegatedCodeEditRequest,
)
from omnimarket.nodes.node_lane_push_effect.handlers.handler_lane_push_prepare import (
    COMMIT_WORKSPACE,
    PREPARE_CONTEXT,
    PREPARE_STEP,
    HandlerLaneCommit,
    HandlerLanePushPrepare,
)
from omnimarket.nodes.node_lane_push_effect.models.model_lane_push import (
    ModelLaneCommitRequest,
    ModelLanePrepareJob,
    ModelLanePrepareRequest,
    ModelLanePrepareResult,
)

pytestmark = pytest.mark.unit

Capture = tuple[ModelLanePrepareJob, ModelLanePrepareRequest]
_OTHER_RUN = "5cd4ce68-8839-44fa-b289-efccfaeeba21"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        env=scrub_git_location_env(os.environ),
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.name", "Fixture")
    _git(tmp_path, "config", "user.email", "fixture@example.invalid")
    (tmp_path / "base.py").write_text("label = 'old'\n")
    (tmp_path / "old.py").write_text("other = 7\n")
    _git(tmp_path, "add", "base.py", "old.py")
    _git(tmp_path, "commit", "-qm", "Fixture base")
    return tmp_path


def _capture(repo: Path, paths: tuple[str, ...]) -> Capture:
    diff = read_worktree_diff(repo, scrub_git_location_env(os.environ))
    raw = diff.encode()
    digest = hashlib.sha256(raw).hexdigest()
    loop = "97d20fca-c119-4d10-848f-891a83f54eb6"
    delegate = "35b40845-4223-4039-9b6c-a986fe748a22"
    declared = ModelDeclaredCheck(name="syntax", argv=("ruff", "check", "base.py"))
    request = ModelDelegatedCodeEditRequest(
        correlation_id=loop,
        task="Change the label",
        workspace_root=str(repo),
        writable_globs=("*.py",),
        checks=(declared,),
    )
    result = ModelCodeEditResult(
        loop_run_id=loop,
        status=EnumCodeEditStatus.ACCEPTED,
        turns=1,
        delegate_run_ids=(delegate,),
        diff_sha256=digest,
        changed_paths=paths,
        checks=(ModelCheckResult(name=declared.name, status="passed", exit_code=0),),
    )
    receipt = {
        "schema": "delegated-code-edit-loop-receipt.v2",
        "loop_run_id": loop,
        "correlation_id": loop,
        "delegate_run_ids": [delegate],
        "request": request.model_dump(mode="json"),
        "result": result.model_dump(mode="json"),
        "diff": diff,
        "checks": [c.model_dump(mode="json") for c in result.checks],
        "code_job": None,
        "code_job_events": None,
        "resumes": [],
        "superseded_turns": [],
        "turns": [{"turn": 1, "run_id": delegate}],
        "rubric_verdict": {},
        "resume": {"diff_sha256": digest, "resumable": False},
        "error": None,
    }
    _git(repo, "add", "-A")
    job = ModelLanePrepareJob(
        repository="Org/project",
        base_branch="main",
        base_sha=_git(repo, "rev-parse", "HEAD"),
        branch="new-change",
        loop_run_id=loop,
        correlation_id=loop,
        diff_sha256=digest,
        diff_bytes=len(raw),
        max_diff_bytes=len(raw),
        timeout_seconds=10,
        expected_tree=_git(repo, "write-tree"),
    )
    return job, ModelLanePrepareRequest.model_validate(
        {
            "repository": job.repository,
            "base_branch": job.base_branch,
            "base_sha": job.base_sha,
            "branch": job.branch,
            "receipt": receipt,
        }
    )


@pytest.fixture
def capture(repo: Path) -> Capture:
    (repo / "base.py").write_text("label = 'café'\n")
    (repo / "added.py").write_text("answer = 42\n")
    return _capture(repo, ("added.py", "base.py"))


async def _run(
    repo: Path, job: ModelLanePrepareJob, request: ModelLanePrepareRequest
) -> ModelLanePrepareResult:
    container = ModelONEXContainer()
    binding = SimpleNamespace(repository_path=repo, job=job)
    await container.service_registry.register_instance(PREPARE_CONTEXT, binding)
    return await HandlerLanePushPrepare(container).handle(request)


async def _refused(
    repo: Path, job: ModelLanePrepareJob, request: ModelLanePrepareRequest
) -> None:
    result = await _run(repo, job, request)
    assert not result.prepared
    assert result.tree_sha is None
    assert result.reason


async def test_prepare_reconstructs_the_pinned_tree(
    repo: Path, capture: Capture
) -> None:
    job, request = capture
    result = await _run(repo, job, request)
    assert result.prepared, result.reason
    assert result.tree_sha == job.expected_tree
    assert result.changed_paths == ("added.py", "base.py")


async def test_computed_tree_without_a_pin_stays_unverified(
    repo: Path, capture: Capture
) -> None:
    job, request = capture
    unpinned = job.model_copy(update={"expected_tree": None})
    result = await _run(repo, unpinned, request)
    assert not result.prepared
    assert result.reason == "tree_unverified"
    assert result.tree_sha == job.expected_tree


async def test_matching_correlation_ids_must_also_identify_the_loop(
    repo: Path, capture: Capture
) -> None:
    job, request = capture
    wire = request.model_dump(mode="json", by_alias=True)
    wire["receipt"]["correlation_id"] = _OTHER_RUN
    wire["receipt"]["request"]["correlation_id"] = _OTHER_RUN
    other = job.model_copy(update={"correlation_id": _OTHER_RUN})
    assert other.correlation_id != other.loop_run_id
    await _refused(repo, other, ModelLanePrepareRequest.model_validate(wire))


async def test_local_apply_config_cannot_strip_recorded_spaces(repo: Path) -> None:
    (repo / "added.py").write_text("answer = 42  \n")
    job, request = _capture(repo, ("added.py",))
    assert "+answer = 42  \n" in request.receipt.diff
    _git(repo, "config", "apply.whitespace", "fix")
    result = await _run(repo, job, request)
    assert result.prepared, result.reason
    assert result.tree_sha == job.expected_tree


async def test_checkout_and_index_are_neither_source_nor_destination(
    repo: Path, capture: Capture
) -> None:
    job, request = capture
    # Add an unrelated commit, then leave three different versions of base.py.
    (repo / "unrelated.py").write_text("new = True\n")
    _git(repo, "add", "unrelated.py")
    _git(repo, "commit", "-qm", "Other fixture commit", "--only", "--", "unrelated.py")
    (repo / "base.py").write_text("staged = True\n")
    _git(repo, "add", "base.py")
    (repo / "base.py").write_text("dirty = True\n")
    head = _git(repo, "rev-parse", "HEAD")
    index = _git(repo, "write-tree")
    assert head != job.base_sha
    assert index != job.expected_tree
    result = await _run(repo, job, request)
    assert result.prepared, result.reason
    assert result.tree_sha == job.expected_tree
    assert result.changed_paths == ("added.py", "base.py")
    assert _git(repo, "rev-parse", "HEAD") == head
    assert _git(repo, "write-tree") == index
    assert (repo / "base.py").read_text() == "dirty = True\n"


@pytest.mark.parametrize(
    ("field", "other"),
    [("repository", "Org/other"), ("base_branch", "dev"), ("branch", "other-change")],
)
async def test_receiver_binds_the_job(
    repo: Path, capture: Capture, field: str, other: str
) -> None:
    job, request = capture
    await _refused(repo, job, request.model_copy(update={field: other}))


async def test_different_base_commit_even_with_identical_tree(
    repo: Path, capture: Capture
) -> None:
    job, request = capture
    # A second real commit with identical files makes the patch still applicable.
    _git(repo, "restore", "--staged", "--", "added.py", "base.py")
    _git(repo, "commit", "-qm", "Distinct fixture base", "--allow-empty")
    other = _git(repo, "rev-parse", "HEAD")
    assert _git(repo, "rev-parse", "HEAD^{tree}") == _git(
        repo, "rev-parse", f"{job.base_sha}^{{tree}}"
    )
    await _refused(repo, job, request.model_copy(update={"base_sha": other}))


async def test_independent_expected_tree(repo: Path, capture: Capture) -> None:
    job, request = capture
    other = _git(repo, "rev-parse", "HEAD^{tree}")
    assert other != job.expected_tree
    await _refused(repo, job.model_copy(update={"expected_tree": other}), request)


@pytest.mark.parametrize("field", ["diff_bytes", "max_diff_bytes"])
async def test_diff_limits_count_utf8_bytes(
    repo: Path, capture: Capture, field: str
) -> None:
    job, request = capture
    characters = len(request.receipt.diff)
    assert characters < job.diff_bytes
    await _refused(repo, job.model_copy(update={field: characters}), request)


@pytest.mark.parametrize(
    "redigest", [False, True], ids=["same-bytes-count", "redigested"]
)
async def test_patch_and_internal_digest_cannot_supersede_the_job(
    repo: Path, capture: Capture, *, redigest: bool
) -> None:
    job, request = capture
    wire = request.model_dump(mode="json", by_alias=True)
    receipt = wire["receipt"]
    changed = receipt["diff"].replace("café", "cafè")
    assert len(changed.encode()) == job.diff_bytes
    digest = hashlib.sha256(changed.encode()).hexdigest()
    assert digest != job.diff_sha256
    receipt["diff"] = changed
    if redigest:
        receipt["result"]["diff_sha256"] = receipt["resume"]["diff_sha256"] = digest
    changed_request = ModelLanePrepareRequest.model_validate(wire)
    result = await _run(repo, job, changed_request)
    assert not result.prepared
    assert result.reason == "diff_digest"
    assert result.tree_sha is None


@pytest.mark.parametrize(
    ("part", "key", "value"),
    [
        ("", "schema", "delegated-code-edit-loop-receipt.v1"),
        ("", "loop_run_id", _OTHER_RUN),
        ("", "correlation_id", _OTHER_RUN),
        ("request", "correlation_id", _OTHER_RUN),
        ("result", "loop_run_id", _OTHER_RUN),
        ("result", "diff_sha256", "0" * 64),
        ("resume", "diff_sha256", "0" * 64),
        ("", "diff_truncated", True),
        ("", "delegate_run_ids", [_OTHER_RUN]),
        ("result", "status", "checks_failed"),
        ("result", "changed_paths", ["added.py"]),
        ("result", "changed_paths", ["base.py", "added.py", "phantom.py"]),
        ("", "checks", []),
        ("request", "checks", []),
        ("result", "checks", []),
    ],
)
async def test_receipt_cannot_change_or_omit_evidence(
    repo: Path, capture: Capture, part: str, key: str, value: object
) -> None:
    job, request = capture
    wire = request.model_dump(mode="json", by_alias=True)
    receipt = wire["receipt"]
    target = receipt[part] if part else receipt
    target[key] = value
    if key == "schema" or (part == "request" and key == "checks"):
        with pytest.raises(ValidationError, match=key):
            ModelLanePrepareRequest.model_validate(wire)
        return
    await _refused(repo, job, ModelLanePrepareRequest.model_validate(wire))


@pytest.mark.parametrize(
    ("field", "value"), [("name", "other"), ("exit_code", 1), ("status", "failed")]
)
async def test_even_matching_copies_must_pass_the_declared_check(
    repo: Path, capture: Capture, field: str, value: object
) -> None:
    job, request = capture
    wire = request.model_dump(mode="json", by_alias=True)
    receipt = wire["receipt"]
    for section in (receipt, receipt["result"]):
        section["checks"][0][field] = value
    await _refused(repo, job, ModelLanePrepareRequest.model_validate(wire))


@pytest.mark.parametrize("rename", [False, True], ids=["deletion", "rename"])
async def test_omitted_old_path_is_detected_from_git(
    repo: Path, *, rename: bool
) -> None:
    (repo / "base.py").write_text("label = 'other'\n")
    if rename:
        _git(repo, "mv", "old.py", "new.py")
    else:
        _git(repo, "rm", "-q", "old.py")
    # Leave the old path out but retain an ordinary, readable +++ b/ header.
    job, request = _capture(repo, ("base.py", "new.py") if rename else ("base.py",))
    assert "old.py" in request.receipt.diff
    await _refused(repo, job, request)


async def test_commit_refuses_a_receipt_without_explicit_completeness(
    repo: Path, capture: Capture
) -> None:
    job, request = capture
    assert "diff_truncated" not in request.receipt.model_fields_set
    container = ModelONEXContainer()
    binding = SimpleNamespace(repository_path=repo, job=job)
    await container.service_registry.register_instance(PREPARE_CONTEXT, binding)
    result = await HandlerLaneCommit(container).handle(
        ModelLaneCommitRequest(edit=request, message="Update label")
    )
    assert result.reason == "diff_unproven"
    assert result.commit_sha is None
    assert _git(repo, "rev-parse", "HEAD") == job.base_sha


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        ("exit 0", "committed"),
        ("exit 0", "checkout_base_mismatch"),
        ("exit 0", "checkout_not_clean"),
        ("exit 0", "isolated_checkout_required"),
        (
            'if [ "$(git rev-list --count HEAD)" = 2 ]; then git commit --allow-empty -qm second; fi',
            "commit_parent_mismatch",
        ),
        (
            'if [ "$(git log -1 --format=%s)" = "Update label" ]; then git commit --amend -qm rewritten; fi',
            "commit_count_mismatch",
        ),
        ("echo new > extra.py", "hook_changed_checkout"),
        ("echo rewrite >> base.py", "hook_changed_checkout"),
        ("echo rewrite >> base.py && git add base.py", "commit_tree_mismatch"),
        ("echo new > extra.py && git add extra.py", "commit_tree_mismatch"),
        ("exit 1", "git_refused"),
    ],
)
async def test_real_checkout_hooks(
    script: str,
    expected: str,
    repo: Path,
    capture: Capture,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    job, request = capture
    isolated = tmp_path_factory.mktemp("worker")
    _git(isolated, "init", "-q", "-b", "main")
    _git(isolated, "config", "user.name", "Fixture")
    _git(isolated, "config", "user.email", "fixture@example.invalid")
    shutil.copytree(
        repo / ".git/objects", isolated / ".git/objects", dirs_exist_ok=True
    )
    _git(isolated, "checkout", "--detach", job.base_sha)
    if expected == "checkout_base_mismatch":
        _git(isolated, "commit", "--allow-empty", "-qm", "Different base")
    if expected == "checkout_not_clean":
        (isolated / "extra.py").write_text("unrelated")
    before = _git(isolated, "rev-parse", "HEAD")
    event = (
        "post-commit"
        if expected in {"commit_parent_mismatch", "commit_count_mismatch"}
        else "pre-commit"
    )
    hook = isolated / ".git/hooks" / event
    hook.write_text("#!/bin/sh\n" + script + "\n")
    hook.chmod(0o755)
    container = ModelONEXContainer()
    await container.service_registry.register_instance(
        PREPARE_CONTEXT, SimpleNamespace(repository_path=repo, job=job)
    )
    await container.service_registry.register_instance(
        PREPARE_STEP, HandlerLanePushPrepare(container)
    )
    await container.service_registry.register_instance(
        COMMIT_WORKSPACE,
        SimpleNamespace(
            checkout=isolated, offline_isolated=expected != "isolated_checkout_required"
        ),
    )
    receipt = request.receipt.model_copy(update={"diff_truncated": False})
    edit = request.model_copy(update={"receipt": receipt})
    data = ModelLaneCommitRequest(edit=edit, message="Update label").model_dump_json(
        by_alias=True
    )
    result = await HandlerLaneCommit(container).handle(
        ModelLaneCommitRequest.model_validate_json(data)
    )
    if expected.startswith(("checkout_", "isolated_")):
        assert _git(isolated, "rev-parse", "HEAD") == before
    if expected == "commit_parent_mismatch":
        assert _git(isolated, "rev-list", "--count", "HEAD") == "3"
    if expected == "commit_count_mismatch":
        assert _git(isolated, "log", "-1", "--format=%s") == "rewritten"
    assert result.reason == expected
    assert _git(repo, "rev-parse", "HEAD") == job.base_sha
    if expected == "committed":
        assert result.commit_sha == _git(isolated, "rev-parse", "HEAD")
        assert _git(isolated, "rev-parse", "HEAD^") == job.base_sha
        assert _git(isolated, "rev-parse", "HEAD^{tree}") == job.expected_tree
    else:
        assert result.commit_sha is None


@pytest.mark.parametrize(
    ("fault", "expected"),
    [
        ("base", "source_mismatch"),
        ("byte", "diff_digest"),
        ("path", "paths_mismatch"),
        ("cut", "diff_size"),
        ("missing", "diff_unproven"),
    ],
)
async def test_commit_stops_before_checkout(
    repo: Path, capture: Capture, fault: str, expected: str
) -> None:
    job, request = capture
    supplied = ModelLaneCommitRequest(edit=request, message="Update label")
    wire = ModelLaneCommitRequest.model_validate_json(
        supplied.model_dump_json(by_alias=True)
    ).model_dump(mode="json", by_alias=True)
    receipt = wire["edit"]["receipt"]
    if fault != "missing":
        receipt["diff_truncated"] = fault == "cut"
    if fault == "base":
        wire["edit"]["base_sha"] = "b" * 40
    if fault == "byte":
        receipt["diff"] = receipt["diff"].replace("answer = 42", "answer = 43")
        assert receipt["diff"] != request.receipt.diff
    if fault == "path":
        receipt["result"]["changed_paths"] = ["base.py"]
    container = ModelONEXContainer()
    await container.service_registry.register_instance(
        PREPARE_CONTEXT, SimpleNamespace(repository_path=repo, job=job)
    )
    await container.service_registry.register_instance(
        PREPARE_STEP, HandlerLanePushPrepare(container)
    )
    # Deliberately no commit workspace. Even resolving it here is a bug.
    result = await HandlerLaneCommit(container).handle(
        ModelLaneCommitRequest.model_validate(wire)
    )
    assert result.reason == expected
    assert result.commit_sha is None
    assert _git(repo, "rev-parse", "HEAD") == job.base_sha


async def test_commit_honors_the_injected_refusal(capture: Capture) -> None:
    _, request = capture
    receipt = request.receipt.model_copy(update={"diff_truncated": False})
    edit = request.model_copy(update={"receipt": receipt})
    prepare = AsyncMock(
        return_value=ModelLanePrepareResult(prepared=False, reason="external_refusal")
    )
    container = ModelONEXContainer()
    await container.service_registry.register_instance(
        PREPARE_STEP, SimpleNamespace(handle=prepare)
    )
    result = await HandlerLaneCommit(container).handle(
        ModelLaneCommitRequest(edit=edit, message="Do not commit")
    )
    prepare.assert_awaited_once_with(edit)
    assert result.reason == "external_refusal"
    assert result.commit_sha is None


async def test_ambient_credential_reaches_neither_git_nor_hooks(
    repo: Path,
    capture: Capture,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job, request = capture
    isolated = tmp_path_factory.mktemp("worker")
    _git(isolated, "init", "-q", "-b", "main")
    _git(isolated, "config", "user.name", "Fixture")
    _git(isolated, "config", "user.email", "fixture@example.invalid")
    shutil.copytree(
        repo / ".git/objects", isolated / ".git/objects", dirs_exist_ok=True
    )
    _git(isolated, "checkout", "--detach", job.base_sha)
    outside = tmp_path_factory.mktemp("seen")
    git_log, hook_log = outside / "git.env", outside / "hook.env"
    hook = isolated / ".git/hooks/pre-commit"
    hook.write_text(f"#!/bin/sh\nenv > '{hook_log}'\n")
    hook.chmod(0o755)
    # A recording git ahead of the real one sees the environment of every call.
    wrapper = outside / "git"
    wrapper.write_text(
        f"#!/bin/sh\nenv >> '{git_log}'\nexec '{shutil.which('git')}' \"$@\"\n"
    )
    wrapper.chmod(0o755)
    monkeypatch.setenv("PATH", f"{outside}{os.pathsep}{os.environ['PATH']}")
    names = ("GH_TOKEN", "GITHUB_TOKEN", "GIT_ASKPASS", "SSH_AUTH_SOCK")
    for name in names:
        monkeypatch.setenv(name, "fixture-only")
    container = ModelONEXContainer()
    await container.service_registry.register_instance(
        PREPARE_CONTEXT, SimpleNamespace(repository_path=repo, job=job)
    )
    await container.service_registry.register_instance(
        PREPARE_STEP, HandlerLanePushPrepare(container)
    )
    await container.service_registry.register_instance(
        COMMIT_WORKSPACE,
        SimpleNamespace(checkout=isolated, offline_isolated=True),
    )
    receipt = request.receipt.model_copy(update={"diff_truncated": False})
    edit = request.model_copy(update={"receipt": receipt})
    result = await HandlerLaneCommit(container).handle(
        ModelLaneCommitRequest(edit=edit, message="Update label")
    )
    assert result.reason == "committed"
    for log in (git_log, hook_log):
        seen = {line.partition("=")[0] for line in log.read_text().splitlines()}
        assert "GIT_TERMINAL_PROMPT" in seen
        assert seen.isdisjoint(names)


@pytest.mark.parametrize("linked", [False, True], ids=["itself", "linked-worktree"])
async def test_commit_is_never_made_in_the_shared_checkout(
    repo: Path,
    capture: Capture,
    tmp_path_factory: pytest.TempPathFactory,
    *,
    linked: bool,
) -> None:
    job, request = capture
    # Clean and detached, so only the isolation rule stands between it and a commit.
    _git(repo, "reset", "--hard", "-q")
    _git(repo, "checkout", "-q", "--detach")
    checkout = repo
    if linked:
        checkout = tmp_path_factory.mktemp("linked") / "tree"
        _git(repo, "worktree", "add", "-q", "--detach", str(checkout), job.base_sha)
    container = ModelONEXContainer()
    await container.service_registry.register_instance(
        PREPARE_CONTEXT, SimpleNamespace(repository_path=repo, job=job)
    )
    await container.service_registry.register_instance(
        PREPARE_STEP, HandlerLanePushPrepare(container)
    )
    await container.service_registry.register_instance(
        COMMIT_WORKSPACE,
        SimpleNamespace(checkout=checkout, offline_isolated=True),
    )
    receipt = request.receipt.model_copy(update={"diff_truncated": False})
    edit = request.model_copy(update={"receipt": receipt})
    result = await HandlerLaneCommit(container).handle(
        ModelLaneCommitRequest(edit=edit, message="Update label")
    )
    assert result.reason == "isolated_checkout_required"
    assert result.commit_sha is None
    assert _git(checkout, "rev-parse", "HEAD") == job.base_sha
