# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The image registry's tag keep rule, read only: what could go, and why the rest stays (OMN-28167).

An image in a lab registry is not simply fetchable: a rebuild of the same source is another image. So each removal names the
other copy that proves it can be had again. A tag leaves the primary only when the copy serves the same digest in the same
repository. It leaves the copy only when an archive holds its digest, one digest per line in the declared archive list. A digest
goes only when every tag of it may go. This module removes nothing: the registries refuse deletes until that is switched on, and
the registry's own garbage collection follows a delete.
"""

from __future__ import annotations

import json
import urllib.request
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from ..models.model_lab_disk_hygiene_deployment import ModelRegistryKeep

MANIFEST_TYPES = ", ".join(
    (
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    )
)


@dataclass(frozen=True, slots=True)
class RegistryTag:
    """One tag: the digest it names and when that image was built (None: the registry does not say)."""

    repository: str
    tag: str
    digest: str
    created: datetime | None

    @property
    def ref(self) -> str:
        return f"{self.repository}:{self.tag}"


@dataclass(frozen=True, slots=True)
class RegistryKeepPlan:
    remove_from_primary: list[RegistryTag] = field(default_factory=list)
    remove_from_copy: list[RegistryTag] = field(default_factory=list)
    kept: dict[str, int] = field(default_factory=dict)


def in_use_names(references: Iterable[str]) -> set[str]:
    """Every name a registry listing could give what a reference points at.

    A cluster or an engine names ``<host>/<repository>:<tag>`` or ``...@<digest>``; the registry lists ``<repository>:<tag>``
    and a digest. Each form is added beside the reference itself.
    """
    names: set[str] = set()
    for reference in references:
        named, _, digest = reference.partition("@")
        if digest:
            names.add(digest)
        first, slash, rest = named.partition("/")
        if slash and ("." in first or ":" in first):
            named = rest
        names.update((reference, named))
        if not digest and ":" not in named.rsplit("/", 1)[-1]:
            names.add(f"{named}:latest")
    return names


def plan_registry_keep(
    primary: Iterable[RegistryTag],
    *,
    copy: Iterable[RegistryTag],
    in_use: set[str],
    archived: set[str],
    rule: ModelRegistryKeep,
    now: datetime,
) -> RegistryKeepPlan:
    """The tags the rule lets go, each with its proof. ``in_use`` holds image references and digests."""
    tags = list(primary)
    in_use = in_use_names(in_use)
    repositories: dict[str, list[RegistryTag]] = {}
    for tag in tags:
        repositories.setdefault(tag.repository, []).append(tag)
    cutoff = now - timedelta(days=rule.keep_days)
    keep: dict[tuple[str, str], str] = {}  # (repository, digest) -> why it stays
    for members in repositories.values():
        dated = sorted(
            (t for t in members if t.created is not None),
            key=lambda t: (t.created, t.tag),
            reverse=True,
        )
        newest = {t.digest for t in dated[: rule.newest_tags_per_repo]}
        for t in members:
            key = (t.repository, t.digest)
            if t.digest in in_use or t.ref in in_use:
                keep[key] = "in_use"
            elif t.created is None:
                keep.setdefault(key, "age_unknown")
            elif t.created >= cutoff:
                keep.setdefault(key, "young")
            elif t.digest in newest:
                keep.setdefault(key, "newest")
    held = {(t.repository, t.digest) for t in copy}
    plan = RegistryKeepPlan()
    reasons: Counter[str] = Counter()
    for t in tags:
        key = (t.repository, t.digest)
        if key in keep:
            reasons[keep[key]] += 1
            continue
        if key not in held:
            reasons["no_second_copy"] += 1
            continue
        plan.remove_from_primary.append(t)
        if t.digest in archived:
            plan.remove_from_copy.append(t)
    plan.kept.update(sorted(reasons.items()))
    return plan


def _get(url: str, seconds: float) -> tuple[Any, str]:
    request = urllib.request.Request(url, headers={"Accept": MANIFEST_TYPES})
    with urllib.request.urlopen(request, timeout=seconds) as response:
        return json.load(response), response.headers.get("Docker-Content-Digest", "")


def _created(base: str, manifest: dict[str, Any], seconds: float) -> datetime | None:
    """When the image was built: its config's ``created``; an index is read through its first image."""
    if "manifests" in manifest:
        manifest, _ = _get(
            f"{base}/manifests/{manifest['manifests'][0]['digest']}", seconds
        )
    blob, _ = _get(f"{base}/blobs/{manifest['config']['digest']}", seconds)
    try:
        when = datetime.fromisoformat(str(blob["created"])[:19] + "+00:00")
    except (KeyError, ValueError):
        return None
    return when


def read_registry(url: str, seconds: float) -> list[RegistryTag]:
    """Every tag of a registry over its read API. Raises OSError or ValueError when any read fails: no partial list."""
    if not url.startswith(("http://", "https://")):
        raise ValueError("a registry address is http or https")
    catalog, _ = _get(f"{url}/v2/_catalog?n=100000", seconds)
    tags: list[RegistryTag] = []
    built: dict[str, datetime | None] = {}
    for repository in catalog["repositories"]:
        base = f"{url}/v2/{repository}"
        listed, _ = _get(f"{base}/tags/list", seconds)
        for tag in listed.get("tags") or []:
            manifest, digest = _get(f"{base}/manifests/{tag}", seconds)
            if not digest:
                raise ValueError(f"{repository}:{tag}: the registry named no digest")
            if digest not in built:
                built[digest] = _created(base, manifest, seconds)
            tags.append(RegistryTag(repository, tag, digest, built[digest]))
    return tags
