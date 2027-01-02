# SPDX-FileCopyrightText: 2027 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Compare the captured edit to one pinned Git tree without staging or publishing it."""

from __future__ import annotations

import asyncio
import hashlib
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

from omnimarket.models.model_delegated_code_edit import EnumCodeEditStatus
from omnimarket.nodes.node_lane_push_effect.models.model_lane_push import (
    ModelLaneCommitRequest,
    ModelLaneCommitResult,
    ModelLanePrepareJob,
    ModelLanePrepareReceipt,
    ModelLanePrepareRequest,
    ModelLanePrepareResult,
)
from omnimarket.nodes.node_lane_push_effect.protocols.protocol_lane_push import (
    ProtocolLaneCommitWorkspace,
    ProtocolLanePrepareContext,
    ProtocolLanePreparer,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

PREPARE_STEP: type[Any] = ProtocolLanePreparer
COMMIT_WORKSPACE: type[Any] = ProtocolLaneCommitWorkspace
PREPARE_CONTEXT: type[Any] = ProtocolLanePrepareContext


class HandlerLanePushPrepare:
    """The caller binds a trusted job separately from the untrusted loop output.

    This in-process operation compares bytes, check records and the resulting
    tree. It cannot certify that the recorded commands ran or authorize a push.
    No checkout, hook, credential, branch mutation or remote operation occurs.
    """

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    async def handle(self, request: ModelLanePrepareRequest) -> ModelLanePrepareResult:
        context: ProtocolLanePrepareContext = self._container.get_service(
            PREPARE_CONTEXT
        )
        job = context.job
        try:
            patch = request.receipt.diff.encode("utf-8")
            self._bind(job, request, patch)
            self._check_records(request.receipt)
            tree, paths = await asyncio.to_thread(
                self._reconstruct,
                context.repository_path,
                job.base_sha,
                patch,
                job.timeout_seconds,
            )
            if not paths or paths != tuple(
                sorted(request.receipt.result.changed_paths)
            ):
                raise ValueError("paths_mismatch")
            if job.expected_tree is not None and tree != job.expected_tree:
                raise ValueError("tree_mismatch")
            return ModelLanePrepareResult(
                prepared=job.expected_tree is not None,
                reason="tree_matched" if job.expected_tree else "tree_unverified",
                tree_sha=tree,
                changed_paths=paths,
            )
        except subprocess.TimeoutExpired:
            return ModelLanePrepareResult(prepared=False, reason="git_timeout")
        except subprocess.CalledProcessError:
            return ModelLanePrepareResult(prepared=False, reason="git_refused")
        except (UnicodeError, OSError):
            return ModelLanePrepareResult(prepared=False, reason="unreadable_input")
        except ValueError as exc:
            return ModelLanePrepareResult(prepared=False, reason=str(exc))

    @staticmethod
    def _bind(
        job: ModelLanePrepareJob, request: ModelLanePrepareRequest, patch: bytes
    ) -> None:
        receipt = request.receipt
        if (job.repository, job.base_branch, job.base_sha, job.branch) != (
            request.repository,
            request.base_branch,
            request.base_sha,
            request.branch,
        ):
            raise ValueError("source_mismatch")
        if not (
            job.correlation_id
            == receipt.correlation_id
            == receipt.request.correlation_id
            == job.loop_run_id
            == receipt.loop_run_id
            == receipt.result.loop_run_id
        ):
            raise ValueError("run_mismatch")
        if (
            receipt.diff_truncated
            or not patch
            or not (len(patch) == job.diff_bytes <= job.max_diff_bytes)
        ):
            raise ValueError("diff_size")
        if not (
            job.diff_sha256
            == receipt.result.diff_sha256
            == receipt.resume.diff_sha256
            == hashlib.sha256(patch).hexdigest()
        ):
            raise ValueError("diff_digest")

    @staticmethod
    def _check_records(receipt: ModelLanePrepareReceipt) -> None:
        result = receipt.result
        if (
            result.status is not EnumCodeEditStatus.ACCEPTED
            or receipt.error is not None
            or result.terminal_failure_cause is not None
            or result.limit_reached
            or result.resumable
            or receipt.resume.resumable
        ):
            raise ValueError("loop_not_accepted")
        if (
            not receipt.delegate_run_ids
            or receipt.delegate_run_ids != result.delegate_run_ids
        ):
            raise ValueError("delegate_mismatch")
        if not result.checks or result.checks != receipt.checks:
            raise ValueError("check_mismatch")
        names = sorted(check.name for check in receipt.request.checks)
        if sorted(check.name for check in result.checks) != names:
            raise ValueError("check_set")
        if any(c.status != "passed" or c.exit_code != 0 for c in result.checks):
            raise ValueError("check_failed")

    @staticmethod
    def _reconstruct(
        repository: Path, base_sha: str, patch: bytes, timeout_seconds: int
    ) -> tuple[str, tuple[str, ...]]:
        # The index and objects created by apply live only for this call.
        # Resolve the local object store once, including for linked worktrees.
        with TemporaryDirectory() as scratch:
            root = Path(scratch)
            env = {
                "PATH": os.pathsep.join(os.get_exec_path()),
                "GIT_INDEX_FILE": str(root / "index"),
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_ALLOW_PROTOCOL": "",
            }

            def git(*args: str, data: bytes = b"") -> bytes:
                return subprocess.run(
                    ["git", "--no-lazy-fetch", "--no-replace-objects", *args],
                    cwd=repository,
                    env=dict(env),
                    input=data,
                    check=True,
                    capture_output=True,
                    timeout=timeout_seconds,
                ).stdout

            top = Path(
                os.fsdecode(git("rev-parse", "--show-toplevel").removesuffix(b"\n"))
            )
            if top.resolve() != repository.resolve():
                raise ValueError("repository_root")
            objects = os.fsdecode(
                git(
                    "rev-parse", "--path-format=absolute", "--git-path", "objects"
                ).removesuffix(b"\n")
            )
            if os.pathsep in objects or not Path(objects).is_dir():
                raise ValueError("objects_unreadable")
            (root / "objects").mkdir()
            env.update(
                GIT_OBJECT_DIRECTORY=str(root / "objects"),
                GIT_ALTERNATE_OBJECT_DIRECTORIES=objects,
            )
            if git("cat-file", "-t", base_sha) != b"commit\n":
                raise ValueError("base_not_commit")
            git("read-tree", base_sha)
            git("apply", "--cached", "--whitespace=nowarn", "-", data=patch)
            files = git(
                "diff",
                "--cached",
                "--no-renames",
                "--name-only",
                "-z",
                base_sha,
                "--",
            )
            paths = tuple(sorted(p.decode("utf-8") for p in files.split(b"\0") if p))
            return git("write-tree").decode("ascii").strip(), paths


class HandlerLaneCommit:
    """Create a local commit only in the worker's independently provisioned checkout."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    async def handle(self, request: ModelLaneCommitRequest) -> ModelLaneCommitResult:
        edit = request.edit
        if "diff_truncated" not in edit.receipt.model_fields_set:
            return ModelLaneCommitResult(reason="diff_unproven")
        prepare: ProtocolLanePreparer = self._container.get_service(PREPARE_STEP)
        prepared = await prepare.handle(edit)
        if not prepared.prepared:
            return ModelLaneCommitResult(reason=prepared.reason)
        binding: ProtocolLanePrepareContext = self._container.get_service(
            PREPARE_CONTEXT
        )
        workspace: ProtocolLaneCommitWorkspace = self._container.get_service(
            COMMIT_WORKSPACE
        )
        if (
            workspace.offline_isolated is not True
            or workspace.checkout.resolve() == binding.repository_path.resolve()
        ):
            return ModelLaneCommitResult(reason="isolated_checkout_required")
        try:
            sha = await asyncio.to_thread(
                self._commit,
                workspace.checkout,
                binding.job,
                request,
                prepared.changed_paths,
            )
        except subprocess.TimeoutExpired:
            return ModelLaneCommitResult(reason="commit_timeout")
        except subprocess.CalledProcessError:
            return ModelLaneCommitResult(reason="git_refused")
        except (OSError, UnicodeError):
            return ModelLaneCommitResult(reason="checkout_unreadable")
        except ValueError as exc:
            return ModelLaneCommitResult(reason=str(exc))
        return ModelLaneCommitResult(reason="committed", commit_sha=sha)

    @staticmethod
    def _commit(
        checkout: Path,
        job: ModelLanePrepareJob,
        request: ModelLaneCommitRequest,
        paths: tuple[str, ...],
    ) -> str:
        # The worker enforces isolation for hook children. These Git settings
        # additionally prevent implicit fetch and interactive transport.
        env = {
            "PATH": os.pathsep.join(os.get_exec_path()),
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_ALLOW_PROTOCOL": "",
        }

        def git(*args: str, data: bytes = b"") -> bytes:
            return subprocess.run(
                ["git", "--no-lazy-fetch", "--no-replace-objects", *args],
                cwd=checkout,
                env=env,
                input=data,
                capture_output=True,
                timeout=job.timeout_seconds,
                check=True,
            ).stdout

        if not (checkout / ".git").is_dir() or (checkout / ".git").is_symlink():
            raise ValueError("isolated_checkout_required")
        base = job.base_sha.encode("ascii")
        if git("rev-parse", "HEAD").strip() != base:
            raise ValueError("checkout_base_mismatch")
        if git("rev-parse", "--abbrev-ref", "HEAD").strip() != b"HEAD":
            raise ValueError("checkout_attached")
        if git("remote") or git(
            "status", "--porcelain", "--untracked-files=all", "--ignored"
        ):
            raise ValueError("checkout_not_clean")
        git(
            "apply",
            "--index",
            "--whitespace=nowarn",
            "-",
            data=request.edit.receipt.diff.encode(),
        )
        if git("write-tree").decode().strip() != job.expected_tree:
            raise ValueError("staged_tree_mismatch")
        history = git("reflog", "show", "--format=%H", "HEAD").splitlines()
        if not history or history[0] != base:
            raise ValueError("checkout_history_unproven")
        git("commit", "--file=-", data=request.message.encode())
        head = git("rev-parse", "HEAD").decode().strip()
        if git("rev-list", "--parents", "-1", head).split() != [head.encode(), base]:
            raise ValueError("commit_parent_mismatch")
        # A hook can amend a commit without changing the tree or parent.
        # Only one new HEAD entry may precede the worker's original history.
        if git("reflog", "show", "--format=%H", "HEAD").splitlines() != [
            head.encode(),
            *history,
        ]:
            raise ValueError("commit_count_mismatch")
        if git("rev-parse", head + "^{tree}").decode().strip() != job.expected_tree:
            raise ValueError("commit_tree_mismatch")
        changed = git(
            "diff", "--no-renames", "--name-only", "-z", job.base_sha, head, "--"
        )
        if tuple(sorted(s.decode() for s in changed.split(b"\0") if s)) != paths:
            raise ValueError("commit_paths_mismatch")
        if git("status", "--porcelain", "--untracked-files=all", "--ignored"):
            raise ValueError("hook_changed_checkout")
        return head
