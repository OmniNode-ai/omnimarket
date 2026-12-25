# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Build provenance of a dev runtime on Kubernetes: the commit the deployment's image tag names.

The tag names one commit of one repository: the lab dev build stamps omnimarket's, other builds omnibase_infra's, and a
branch build names the branch commit after its infix. A merge in that commit's history is in the running build. A
repository the tag names no commit of is an unread cause, never "not in the build".
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Iterable
from pathlib import Path

from omnimarket.handlers.lab_rollout_decision import parse_build_tag
from omnimarket.models.model_merged_running_count import (
    ModelMrcEvidence,
    ModelMrcEvidenceRead,
)
from omnimarket.models.model_runtime_host_reads import (
    ModelRuntimeHostReadOverlay,
    ModelRuntimeRepoRef,
)
from omnimarket.nodes.node_merged_change_reading_effect.models.model_merged_change_reading_run import (
    ModelMcrImageBuild,
    ModelMcrKubernetesRead,
)
from omnimarket.nodes.node_merged_change_reading_effect.sources.source_runtime_kubernetes import (
    Runner,
    newest_pod_image,
)
from omnimarket.nodes.node_merged_running_count_effect.sources.source_deployed_provenance import (
    Ancestry,
    commits_reachable,
)


class SourceKubernetesProvenance:
    """Names every merge in the history of the image tag's commit as deployed evidence."""

    def __init__(
        self,
        *,
        kubernetes: ModelMcrKubernetesRead,
        overlay: ModelRuntimeHostReadOverlay,
        image_build: ModelMcrImageBuild,
        kind: str,
        git_timeout_seconds: int,
        home: Path,
        run: Runner,
        ancestry: Ancestry = commits_reachable,
    ) -> None:
        self._kubernetes = kubernetes
        self._overlay = overlay
        self._image_build = image_build
        self._kind = kind
        self._git_timeout = git_timeout_seconds
        self._home = home
        self._run = run
        self._ancestry = ancestry

    def _history(self, entry: ModelRuntimeRepoRef, commit: str) -> frozenset[str]:
        try:
            return self._ancestry(
                self._home / entry.clone_relpath, commit, self._git_timeout
            )
        except (OSError, ValueError, subprocess.SubprocessError):
            return frozenset()

    def read(self, merges: Iterable[tuple[str, int, str]]) -> ModelMrcEvidenceRead:
        """``merges`` are (repository, number, merge sha)."""
        try:
            image = newest_pod_image(self._kubernetes, self._run)
            tag = image.rsplit(":", 1)[-1]
            parsed = parse_build_tag(tag)
            branch = re.match(self._image_build.branch_tag_pattern, tag)
            if branch is not None:
                commit = branch["sha"]
                built = parse_build_tag(tag[: tag.index("-", tag.index("-") + 1)])
            elif parsed is not None:
                commit, built = parsed[1], parsed
            else:
                raise ValueError("the image tag names no build commit")
            if built is None:
                raise ValueError("the image tag names no build time")
        except (KeyError, TypeError, ValueError) as exc:
            return ModelMrcEvidenceRead(
                unread_cause=f"build provenance unreadable: {exc}"[:200]
            )
        pending = [(r.rsplit("/", 1)[-1], n, sha) for r, n, sha in merges if sha]
        evidence: list[ModelMrcEvidence] = []
        causes: list[str] = []
        for entry in self._overlay.repo_refs:
            named = branch is None or entry.repo == self._image_build.branch_repo
            history = self._history(entry, commit) if named else frozenset()
            if not history:
                causes.append(f"{entry.repo}: the image tag names no commit of it")
                continue
            source = self._image_build.source_template.format(
                repo=entry.repo, ref=commit[:12]
            )
            evidence.extend(
                ModelMrcEvidence(
                    repo=entry.repo,
                    kind=self._kind,
                    source=source,
                    number=number,
                    merge_sha=sha,
                    observed_at=built[0],
                )
                for repo, number, sha in pending
                if repo == entry.repo and sha in history
            )
        # Never truncated: a repository whose cause is cut off would read as answered.
        return ModelMrcEvidenceRead(
            evidence=tuple(evidence), unread_cause="; ".join(causes)
        )
