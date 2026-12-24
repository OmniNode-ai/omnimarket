# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Compose the existing lab runtime image through Git and the Docker engine port."""

from __future__ import annotations

import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from omnimarket.models.docker_engine import (
    EnumDockerEngineOperation,
    ModelDockerEngineRequest,
    ModelDockerEngineResult,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    ImageTagReader,
    LabRolloutContext,
    ProtocolCommandRunner,
    repository_of,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models.model_lab_build import (
    ModelLabBuildRequest,
)

_GIT_IDENTITY = (
    "-c",
    "user.name=lab-branch-deploy",
    "-c",
    "user.email=lab@example.invalid",
)


class DevMergeConflictError(RuntimeError):
    """The head does not merge with the dev tip; ``files`` are the paths in conflict."""

    def __init__(self, files: tuple[str, ...], dev_tip: str, merge_base: str) -> None:
        self.files = files
        self.dev_tip = dev_tip
        self.merge_base = merge_base
        super().__init__(
            f"the head conflicts with the dev tip {dev_tip[:12]} in: {', '.join(files) or 'unknown files'}"
        )


@dataclass(frozen=True)
class DevMerge:
    """What the build context holds: the head, the dev tip, their merge base and the dev commits the context lacks."""

    head: str
    dev_tip: str
    merge_base: str
    dev_commits_absent: int

    def facts(self) -> str:
        return (
            f"head={self.head[:12]} dev_tip={self.dev_tip[:12]} merge_base={self.merge_base[:12]} "
            f"dev_commits_absent={self.dev_commits_absent}"
        )


class BranchImageBuilder:
    """Image capabilities only. No cluster effects."""

    def __init__(
        self,
        ctx: LabRolloutContext,
        runner: ProtocolCommandRunner,
        *,
        settings: Mapping[str, Any],
        registry_root: Path,
        scratch_root: Path | None,
        docker: Callable[[ModelDockerEngineRequest], ModelDockerEngineResult],
    ) -> None:
        self._ctx = ctx
        self._runner = runner
        self._settings = settings
        self._registry_root = registry_root
        self._scratch_root = scratch_root
        self._docker_call = docker

    def _docker(self, request: ModelDockerEngineRequest) -> ModelDockerEngineResult:
        result = self._docker_call(request)
        if result.operation != request.operation or result.code != 0:
            raise RuntimeError(
                f"docker {request.operation.value} failed with exit {result.code}: {result.detail}"
            )

        return result

    def _push_reference(self, tag: str) -> str:
        host = urlparse(self._ctx.value("registry_url")).netloc
        repository = repository_of(self._ctx.value("image_runtime"))
        return f"{host}/{repository}:{tag}"

    def _require_commit(self, source: Path, sha: str) -> None:
        present = self._runner.run(
            ("git", "-C", str(source), "cat-file", "-e", f"{sha}^{{commit}}"), env={}
        )
        if present.returncode != 0:
            raise RuntimeError(
                f"the registry clone at {source} does not hold {sha}; refresh it before deploying the branch"
            )

    def _merge_dev(self, source: Path, sha: str, work: Path) -> tuple[Path, DevMerge]:
        """Merge the head with the registry's dev tip in a throwaway clone of the registry clone; nothing is pushed."""
        dev_ref = str(self._settings["dev_ref"])
        dev_tip = self._ctx.run(
            ("git", "-C", str(source), "rev-parse", "--verify", f"{dev_ref}^{{commit}}")
        ).strip()
        if not dev_tip:
            raise RuntimeError(f"the registry clone at {source} holds no {dev_ref}")
        clone = work / "merge"
        # --shared reads the registry clone's objects by alternates, so the head and the tip are present by sha.
        self._ctx.run(
            (
                "git",
                "clone",
                "--quiet",
                "--shared",
                "--no-checkout",
                str(source),
                str(clone),
            )
        )
        git = ("git", "-C", str(clone), *_GIT_IDENTITY)
        self._ctx.run((*git, "checkout", "--quiet", "--detach", sha))
        merge_base = self._ctx.run((*git, "merge-base", sha, dev_tip)).strip()
        merged = self._runner.run(
            (*git, "merge", "--quiet", "--no-edit", "--no-ff", dev_tip), env={}
        )
        if merged.returncode != 0:
            listed = self._runner.run(
                (*git, "diff", "--name-only", "--diff-filter=U"), env={}
            )
            files = tuple(line for line in listed.stdout.splitlines() if line.strip())
            raise DevMergeConflictError(files, dev_tip, merge_base)
        commit = self._ctx.run((*git, "rev-parse", "HEAD")).strip()
        absent = int(
            self._ctx.run((*git, "rev-list", "--count", dev_tip, f"^{commit}")).strip()
        )
        return clone, DevMerge(sha, dev_tip, merge_base, absent)

    def _build(
        self, clone: Path, target: str, base: str, sha: str, timeout: int
    ) -> None:
        tree = clone.parent / "ctx"
        tree.mkdir()
        tarball = clone.parent / "head.tar"
        self._ctx.run(
            (
                "git",
                "-C",
                str(clone),
                "archive",
                "--format=tar",
                f"--output={tarball}",
                "HEAD",
            )
        )
        self._ctx.run(("tar", "-x", "-f", str(tarball), "-C", str(tree)))
        self._docker(
            ModelDockerEngineRequest(
                operation=EnumDockerEngineOperation.BUILD_IMAGE,
                reference=target,
                dockerfile=str(tree / str(self._settings["dockerfile"])),
                context=str(tree),
                build_args=(
                    f"{self._settings['base_image_build_arg']}={base}",
                    f"{self._settings['revision_build_arg']}={sha}",
                ),
                timeout_s=timeout,
            )
        )

    def push(self, target: str, timeout: int) -> ModelDockerEngineResult:
        return self._docker(
            ModelDockerEngineRequest(
                operation=EnumDockerEngineOperation.PUSH_IMAGE,
                reference=target,
                timeout_s=timeout,
            )
        )

    def build_and_push(self, sha: str, base_tag: str, tag: str) -> DevMerge:
        source = self._registry_root / "omnimarket"
        self._require_commit(source, sha)
        target = self._push_reference(tag)
        with tempfile.TemporaryDirectory(
            prefix="lab-branch-build-", dir=self._scratch_root
        ) as root:
            clone, merge = self._merge_dev(source, sha, Path(root))
            timeout = int(self._settings["image_timeout_seconds"])
            self._build(clone, target, self._push_reference(base_tag), sha, timeout)
            self.push(target, timeout)
        repository = repository_of(self._ctx.value("image_runtime"))
        if tag not in ImageTagReader(self._ctx).read_repository_tags(repository):
            raise RuntimeError(f"the registry does not list {tag} after the push")
        return merge

    def installer_revision(self) -> str:
        module = Path(__file__).resolve()
        git = ("git", "-C", str(module.parent))
        root = Path(self._ctx.run((*git, "rev-parse", "--show-toplevel")).strip())
        expected = (
            Path("src/omnimarket/nodes/node_lab_rollout_scheduled_effect/adapters")
            / module.name
        )
        if not root.is_absolute() or module != root / expected:
            raise ValueError("installer is not running from its source checkout")
        self._ctx.run((*git, "ls-files", "--error-unmatch", "--", module.name))
        if self._ctx.run(
            (*git, "status", "--porcelain", "--untracked-files=normal")
        ).strip():
            raise ValueError("uncommitted installer")
        return self._ctx.run((*git, "rev-parse", "--verify", "HEAD")).strip()

    def _check_remote(self, source: Path, request: ModelLabBuildRequest) -> None:
        git = ("git", "-C", str(source))
        self._ctx.run((*git, "check-ref-format", request.ref))
        dev_ref = str(self._settings["dev_ref"]).replace(
            "refs/remotes/origin/", "refs/heads/", 1
        )
        refs = self._ctx.run(
            (*git, "ls-remote", "--refs", "--exit-code", "origin", dev_ref, request.ref)
        )
        if request.ref == dev_ref or sorted(refs.splitlines()) != sorted(
            [f"{request.dev_tip}\t{dev_ref}", f"{request.head}\t{request.ref}"]
        ):
            raise ValueError("remote revision mismatch")

    def build_pinned(
        self, request: ModelLabBuildRequest, target: str, base: str, timeout: int
    ) -> None:
        source = self._registry_root / "omnimarket"
        self._check_remote(source, request)
        self._require_commit(source, request.head)
        with tempfile.TemporaryDirectory(
            prefix="lab-branch-build-", dir=self._scratch_root
        ) as root:
            clone, merge = self._merge_dev(source, request.head, Path(root))
            tree = self._ctx.run(
                ("git", "-C", str(clone), "rev-parse", "HEAD^{tree}")
            ).strip()
            expected = DevMerge(request.head, request.dev_tip, request.merge_base, 0)
            if merge != expected or tree != request.tree:
                raise ValueError("composed source mismatch")
            self._build(clone, target, base, request.head, timeout)
            self._check_remote(source, request)
