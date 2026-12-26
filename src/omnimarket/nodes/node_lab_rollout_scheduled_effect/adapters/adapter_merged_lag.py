# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The two readers behind the merged-not-running alarm: an image's source commit and the merged history (OMN-28116).

The commit is the image's ``com.omninode.omnimarket_vcs_ref`` label, else the commit at the end of its tag. An image
that gives neither, or a commit the clone does not hold, raises, so the caller names the CronJob as unread.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    LabRolloutCommandError,
    LabRolloutContext,
    repository_of,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import ModelMergedChange

REVISION_LABEL = "com.omninode.omnimarket_vcs_ref"
NODES_DIRECTORY = "src/omnimarket/nodes"
_COMMIT = re.compile(r"[0-9a-f]{7,40}")
_TAG_COMMIT = re.compile(r"(?:^|-)([0-9a-f]{7,40})$")
_MANIFEST_TYPES = ", ".join(
    (
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    )
)


def commit_of_labels(labels: Mapping[str, str]) -> str | None:
    """The commit the image's revision label names; ``None`` when it names none (a build records ``unknown``)."""
    value = str(labels.get(REVISION_LABEL, ""))
    return value if _COMMIT.fullmatch(value) else None


def commit_of_tag(tag: str) -> str | None:
    """The commit at the end of a build tag; an all-digit run is a date or a number, not a commit."""
    found = _TAG_COMMIT.search(tag)
    if found is None or found.group(1).isdigit():
        return None
    return found.group(1)


class ImageCommitReader:
    """The omnimarket commit one image holds, read from the registry the settings store names."""

    def __init__(self, ctx: LabRolloutContext) -> None:
        self._ctx = ctx

    def _get(self, path: str) -> dict[str, object]:
        url = self._ctx.value("registry_url").rstrip("/")
        out = self._ctx.run(
            (
                "curl",
                "--fail",
                "--silent",
                "--location",
                "--header",
                f"Accept: {_MANIFEST_TYPES}",
                f"{url}/v2/{path}",
            )
        )
        loaded = json.loads(out)
        if not isinstance(loaded, dict):
            raise ValueError("the registry answered with no object")
        return loaded

    def _labels(self, repository: str, tag: str) -> dict[str, str]:
        manifest = self._get(f"{repository}/manifests/{tag}")
        entries = manifest.get("manifests")
        if isinstance(entries, list):
            digest = next(
                (
                    str(entry.get("digest"))
                    for entry in entries
                    if entry.get("platform", {}).get("os") != "unknown"
                ),
                None,
            )
            if digest is None:
                raise ValueError("the image index lists no platform image")
            manifest = self._get(f"{repository}/manifests/{digest}")
        config = manifest.get("config")
        if not isinstance(config, dict):
            raise ValueError("the manifest names no config")
        blob = self._get(f"{repository}/blobs/{config.get('digest')}")
        inner = blob.get("config")
        labels = inner.get("Labels") if isinstance(inner, dict) else None
        return dict(labels) if isinstance(labels, dict) else {}

    def read_commit(self, image: str, tag: str) -> str:
        try:
            labelled = commit_of_labels(
                self._labels(repository_of(image).strip("/"), tag)
            )
        except (LabRolloutCommandError, ValueError):
            labelled = None
        commit = labelled or commit_of_tag(tag)
        if commit is None:
            raise LabRolloutCommandError(
                "neither the image label nor the tag names a commit"
            )
        return commit


class GitMergedHistory:
    """The merged changes of one clone's dev ref, by node folder."""

    def __init__(self, ctx: LabRolloutContext, clone: Path, ref: str) -> None:
        self._ctx = ctx
        self._clone = clone
        self._ref = ref

    def _git(self, *args: str) -> str:
        return self._ctx.run(("git", "-C", str(self._clone), *args))

    def oldest_missing(self, commit: str, node: str) -> ModelMergedChange | None:
        """The oldest commit on the ref under the node's folder that ``commit`` does not hold, or ``None``."""
        folder = f"{NODES_DIRECTORY}/{node}"
        self._git("cat-file", "-e", f"{commit}^{{commit}}")
        self._git("cat-file", "-e", f"{self._ref}:{folder}")
        changes = self._missing(commit, (folder,))
        return changes[0] if changes else None

    def missing_under(
        self, commit: str, paths: tuple[str, ...]
    ) -> tuple[ModelMergedChange, ...]:
        """Every commit on the ref under the paths that ``commit`` does not hold, oldest first."""
        self._git("cat-file", "-e", f"{commit}^{{commit}}")
        return self._missing(commit, paths)

    def holds(self, commit: str, wanted: str) -> bool:
        """True when ``commit`` holds ``wanted``; raises when the clone lacks either one."""
        for sha in (commit, wanted):
            self._git("cat-file", "-e", f"{sha}^{{commit}}")
        return self._git("rev-list", "--count", f"{commit}..{wanted}").strip() == "0"

    def _missing(
        self, commit: str, paths: tuple[str, ...]
    ) -> tuple[ModelMergedChange, ...]:
        out = self._git(
            "log", "--format=%H%x09%ct%x09%s", f"{commit}..{self._ref}", "--", *paths
        )
        changes = [line.split("\t", 2) for line in out.splitlines() if line]
        return tuple(
            ModelMergedChange(
                sha=sha,
                merged_at=datetime.fromtimestamp(int(merged), UTC),
                subject=subject,
            )
            for sha, merged, subject in sorted(changes, key=lambda c: int(c[1]))
        )


__all__: list[str] = [
    "GitMergedHistory",
    "ImageCommitReader",
    "commit_of_labels",
    "commit_of_tag",
]
