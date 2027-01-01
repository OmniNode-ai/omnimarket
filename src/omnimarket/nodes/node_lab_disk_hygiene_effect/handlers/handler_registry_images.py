# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab image registries: what could go, and the removal of approved old builds (OMN-28167).

The listing names a tag for removal only with another copy that proves it can be had again: a tag leaves the primary only when
the copy serves the same digest in the same repository, and leaves the copy only when an archive holds its digest.

The removal step is switched off unless the request's rule carries ``remove_copy`` or ``remove_primary`` with ``enabled: true``;
no scheduled caller sends such a request. A pass first works the list out again from the store's files and stops, removing
nothing, when it holds a build or a tag the approved list does not: the only difference allowed is fewer builds. Then a build
goes only when every one of these holds, read again immediately before its delete:

* it is on the approved list, whose bytes match the pinned SHA-256, and carries no tag that list does not give it;
* nothing running or kept for a way back names it, by tag, digest or one of its platform manifests;
* its use was not unread when the list was made;
* it is not among the newest builds of its repository and not younger than the declared age;
* no index or attachment that stays needs it;
* for the primary: the copy no longer serves it. The copy goes first.

A read that fails removes nothing. Free space is read before the first delete and after the garbage collection.

The registry API lists tags only, so a manifest with no tag and the time a build was pushed are read from the store's own
layout under ``<root>/docker/registry/v2``.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from ..models.model_registry_images import (
    ModelRegistryImagesRequest,
    ModelRegistryImagesResult,
    ModelRegistryKeep,
    ModelRegistryStoreRemoval,
)

CATALOG_PAGE = 1000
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
    # The manifests an index names (one per platform); empty for a single image.
    children: tuple[str, ...] = ()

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


def keep_reasons(
    tags: Iterable[RegistryTag],
    *,
    in_use: set[str],
    rule: ModelRegistryKeep,
    now: datetime,
) -> dict[tuple[str, str], str]:
    """Why each (repository, digest) the rule keeps stays. ``in_use`` holds image references and digests."""
    in_use = in_use_names(in_use)
    repositories: dict[str, list[RegistryTag]] = {}
    for tag in tags:
        repositories.setdefault(tag.repository, []).append(tag)
    cutoff = now - timedelta(days=rule.keep_days)
    keep: dict[tuple[str, str], str] = {}
    for members in repositories.values():
        dated = sorted(
            (t for t in members if t.created is not None),
            key=lambda t: (t.created, t.tag),
            reverse=True,
        )
        newest = {t.digest for t in dated[: rule.newest_tags_per_repo]}
        for t in members:
            key = (t.repository, t.digest)
            if t.digest in in_use or t.ref in in_use or in_use.intersection(t.children):
                keep[key] = "in_use"
            elif t.created is None:
                keep.setdefault(key, "age_unknown")
            elif t.created >= cutoff:
                keep.setdefault(key, "young")
            elif t.digest in newest:
                keep.setdefault(key, "newest")
    return keep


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
    keep = keep_reasons(tags, in_use=in_use, rule=rule, now=now)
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


def _check_address(url: str) -> None:
    if not url.startswith(("http://", "https://")):
        raise ValueError("a registry address is http or https")


def _repositories(url: str, seconds: float) -> list[str]:
    """The whole catalogue, page by page. A registry refuses a page above its own cap (1000 unless configured)."""
    found: list[str] = []
    page = f"{url}/v2/_catalog?n={CATALOG_PAGE}"
    while page:
        with urllib.request.urlopen(page, timeout=seconds) as response:
            found.extend(json.load(response)["repositories"])
            link = response.headers.get("Link", "")
        # ``</v2/_catalog?last=x&n=1000>; rel="next"``
        page = urljoin(url, link.partition("<")[2].partition(">")[0]) if link else ""
    return found


def read_repository(
    url: str,
    repository: str,
    seconds: float,
    built: dict[str, datetime | None] | None = None,
) -> list[RegistryTag]:
    """Every tag of one repository. Raises OSError or ValueError when any read fails: no partial list."""
    _check_address(url)
    built = {} if built is None else built
    base = f"{url}/v2/{repository}"
    try:
        listed, _ = _get(f"{base}/tags/list", seconds)
    except urllib.error.HTTPError as exc:
        # A repository whose last tag was removed stays in the catalogue and answers 404.
        if exc.code != 404:
            raise
        return []
    tags: list[RegistryTag] = []
    for tag in listed.get("tags") or []:
        manifest, digest = _get(f"{base}/manifests/{tag}", seconds)
        if not digest:
            raise ValueError(f"{repository}:{tag}: the registry named no digest")
        if digest not in built:
            try:
                built[digest] = _created(base, manifest, seconds)
            except (OSError, ValueError, KeyError, IndexError, TypeError):
                built[digest] = None  # an age that cannot be read keeps the build
        children = tuple(m["digest"] for m in manifest.get("manifests") or ())
        tags.append(RegistryTag(repository, tag, digest, built[digest], children))
    return tags


def read_registry(url: str, seconds: float) -> list[RegistryTag]:
    """Every tag of a registry over its read API. Raises OSError or ValueError when any read fails: no partial list."""
    _check_address(url)
    tags: list[RegistryTag] = []
    built: dict[str, datetime | None] = {}
    for repository in _repositories(url, seconds):
        tags.extend(read_repository(url, repository, seconds, built))
    return tags


@dataclass(frozen=True, slots=True)
class StoreBuild:
    """One manifest in one repository."""

    repository: str
    digest: str
    tags: frozenset[str]
    pushed: float
    children: tuple[str, ...] = ()
    subject: str = ""


def _manifest(v2: Path, digest: str) -> dict[str, object]:
    hexed = digest.removeprefix("sha256:")
    data = v2 / "blobs" / "sha256" / hexed[:2] / hexed / "data"
    loaded = json.loads(data.read_bytes())
    if not isinstance(loaded, dict):
        raise ValueError(f"{digest}: not a manifest")
    return loaded


def _store_repositories(top: Path) -> list[str]:
    found: list[str] = []
    waiting = [top]
    while waiting:
        folder = waiting.pop()
        for child in folder.iterdir():
            if child.name == "_manifests":
                found.append(folder.relative_to(top).as_posix())
            elif child.is_dir() and not child.name.startswith("_"):
                waiting.append(child)
    return sorted(found)


def _read_repository(v2: Path, repository: str) -> dict[str, StoreBuild]:
    manifests = v2 / "repositories" / repository / "_manifests"
    tags: dict[str, set[str]] = {}
    pushed: dict[str, float] = {}
    tag_root = manifests / "tags"
    for tag in tag_root.iterdir() if tag_root.is_dir() else ():
        link = tag / "current" / "link"
        if link.is_file():
            digest = link.read_text(encoding="ascii").strip()
            tags.setdefault(digest, set()).add(tag.name)
            pushed[digest] = max(pushed.get(digest, 0.0), link.stat().st_mtime)
    builds: dict[str, StoreBuild] = {}
    revisions = manifests / "revisions" / "sha256"
    for revision in revisions.iterdir() if revisions.is_dir() else ():
        link = revision / "link"
        if not link.is_file():  # a removed manifest leaves its folder behind
            continue
        digest = link.read_text(encoding="ascii").strip()
        manifest = _manifest(v2, digest)
        listed = manifest.get("manifests")
        subject = manifest.get("subject")
        builds[digest] = StoreBuild(
            repository,
            digest,
            frozenset(tags.get(digest, ())),
            max(pushed.get(digest, 0.0), link.stat().st_mtime),
            tuple(m["digest"] for m in listed) if isinstance(listed, list) else (),
            str(subject["digest"]) if isinstance(subject, dict) else "",
        )
    return builds


def read_store(
    root: Path, repository: str = "", push_times: Mapping[tuple[str, str], float] = {}
) -> dict[str, dict[str, StoreBuild]]:
    """Repository to digest to build. ``push_times`` replaces the file times, for a copy whose files carry sync times."""
    v2 = root / "docker" / "registry" / "v2"
    names = [repository] if repository else _store_repositories(v2 / "repositories")
    store: dict[str, dict[str, StoreBuild]] = {}
    for name in names:
        store[name] = {
            digest: StoreBuild(
                name,
                digest,
                build.tags,
                push_times.get((name, digest), build.pushed),
                build.children,
                build.subject,
            )
            for digest, build in _read_repository(v2, name).items()
        }
    return store


def why_kept(
    builds: Mapping[str, StoreBuild],
    *,
    named: set[str],
    held: set[str],
    newest: int,
    keep_days: float,
    now: float,
) -> dict[str, str]:
    """Why each build of one repository stays; a digest absent from the answer may go.

    ``now`` is the time ages and newness are judged at; a build pushed after it is young and takes no newest place.
    ``named`` holds image references without a host (``repo:tag``) and digests; ``held`` the digests whose use was unread.
    """
    kept: dict[str, str] = {}
    tagged = sorted(
        (b for b in builds.values() if b.tags and b.pushed <= now),
        key=lambda b: (-b.pushed, b.digest),
    )
    for build in builds.values():
        if build.digest in held:
            kept[build.digest] = "held_unread"
        elif (
            build.digest in named
            or named.intersection(build.children)
            or any(f"{build.repository}:{tag}" in named for tag in build.tags)
        ):
            kept[build.digest] = "in_use"
        elif now - build.pushed < timedelta(days=keep_days).total_seconds():
            kept[build.digest] = "young"
    for build in tagged[:newest]:
        kept.setdefault(build.digest, "newest")
    waiting = list(kept)
    while waiting:
        parent = builds.get(waiting.pop())
        for child in parent.children if parent else ():
            if child in builds and child not in kept:
                kept[child] = "part_of_kept"
                waiting.append(child)
    for build in builds.values():
        if build.subject in kept:
            kept.setdefault(build.digest, "attached_to_kept")
    return kept


Run = Callable[..., subprocess.CompletedProcess[str]]
Listed = dict[tuple[str, str], frozenset[str]]


class RemovalRefusedError(ValueError):
    """The step cannot start or cannot go on safely: nothing more is removed."""


@dataclass(slots=True)
class RegistryRemovalReport:
    store: str
    dry_run: bool
    removed: list[str] = field(default_factory=list)
    kept: Counter[str] = field(default_factory=Counter)
    free_bytes_before: int | None = None
    free_bytes_after: int | None = None
    refused: str = ""
    errors: list[str] = field(default_factory=list)

    def report(self) -> dict[str, Any]:
        freed = None
        if self.free_bytes_before is not None and self.free_bytes_after is not None:
            freed = self.free_bytes_after - self.free_bytes_before
        return {
            "store": self.store,
            "dry_run": self.dry_run,
            # Under dry_run these are the builds that would go.
            "removed": self.removed,
            "kept": dict(sorted(self.kept.items())),
            "free_bytes_before": self.free_bytes_before,
            "free_bytes_after": self.free_bytes_after,
            "freed_bytes": freed,
            "refused": self.refused,
        }


def _rows(path: str, what: str) -> tuple[bytes, list[dict[str, str]]]:
    """A tab-separated file with a header line. A line of one word names a whole repository."""
    try:
        raw = Path(path).read_bytes()
        lines = [
            line
            for line in raw.decode("utf-8").splitlines()
            if line.strip() and not line.startswith("#")
        ]
    except (OSError, UnicodeError) as exc:
        raise RemovalRefusedError(f"{what} unread: {type(exc).__name__}") from exc
    if not lines:
        return raw, []
    header = lines[0].split("\t")
    if "repository" not in header or "manifest_digest" not in header:
        raise RemovalRefusedError(
            f"{what} has no header naming repository and manifest_digest"
        )
    rows: list[dict[str, str]] = []
    for line in lines[1:]:
        values = line.split("\t")
        if len(values) == 1:
            rows.append({"repository": values[0]})
        elif len(values) == len(header):
            rows.append(dict(zip(header, values, strict=True)))
        else:
            raise RemovalRefusedError(f"{what} has a line that does not fit its header")
    return raw, rows


def read_approved_list(removal: ModelRegistryStoreRemoval) -> Listed:
    """(repository, digest) to the tags the list gives it. Raises when the bytes are not the pinned ones."""
    raw, rows = _rows(removal.approved_list, "approved list")
    if hashlib.sha256(raw).hexdigest() != removal.approved_sha256.lower():
        raise RemovalRefusedError("approved list does not match its pinned SHA-256")
    approved: Listed = {}
    for row in rows:
        digest = row.get("manifest_digest", "")
        if not digest.startswith("sha256:"):
            raise RemovalRefusedError("approved list has a line with no digest")
        tags = row.get("tags", "-")
        approved[(row["repository"], digest)] = frozenset(
            () if tags in ("", "-") else tags.split(",")
        )
    return approved


def _read_held(removal: ModelRegistryStoreRemoval) -> set[tuple[str, str]]:
    if not removal.held_list:
        return set()
    _, rows = _rows(removal.held_list, "held list")
    return {(row["repository"], row.get("manifest_digest", "")) for row in rows}


def _read_push_times(
    removal: ModelRegistryStoreRemoval,
) -> dict[tuple[str, str], float]:
    if not removal.push_times_file:
        return {}
    _, rows = _rows(removal.push_times_file, "push times")
    try:
        return {
            (row["repository"], row["manifest_digest"]): float(row["pushed"])
            for row in rows
        }
    except (KeyError, ValueError) as exc:
        raise RemovalRefusedError("push times has a line with no time") from exc


def _serves(url: str, repository: str, digest: str, seconds: float) -> bool:
    """Whether a registry still answers for a manifest. Only a 404 says it does not."""
    request = urllib.request.Request(
        f"{url}/v2/{repository}/manifests/{digest}",
        method="HEAD",
        headers={"Accept": MANIFEST_TYPES},
    )
    try:
        with urllib.request.urlopen(request, timeout=seconds):
            return True
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        return False


def _delete(url: str, repository: str, digest: str, seconds: float) -> None:
    request = urllib.request.Request(
        f"{url}/v2/{repository}/manifests/{digest}", method="DELETE"
    )
    try:
        with urllib.request.urlopen(request, timeout=seconds):
            return
    except urllib.error.HTTPError as exc:
        # Gone already is the state asked for; anything else (405: deletes are off) stops the step.
        if exc.code != 404:
            raise RemovalRefusedError(
                f"delete refused by the registry: HTTP {exc.code}"
            ) from exc
    except OSError as exc:
        raise RemovalRefusedError(f"delete failed: {type(exc).__name__}") from exc


def _in_use(rule: ModelRegistryKeep, run: Run) -> set[str]:
    listed = run(list(rule.in_use_argv))
    names = set(listed.stdout.split())
    # A cluster that runs nothing is not a reading this step removes on.
    if listed.returncode != 0 or not names:
        raise RemovalRefusedError("images in use unread")
    return names


def _free_space(argv: Sequence[str], run: Run) -> int:
    read = run(list(argv))
    text = read.stdout.strip()
    if read.returncode != 0 or not text.isdigit():
        raise RemovalRefusedError("free space unread")
    return int(text)


class _Pass:
    """One registry's removal pass: every decision is taken on a reading made for that build."""

    def __init__(
        self,
        name: str,
        rule: ModelRegistryKeep,
        removal: ModelRegistryStoreRemoval,
        run: Run,
        now: Callable[[], datetime],
        dry_run: bool,
    ) -> None:
        self.rule = rule
        self.removal = removal
        self.run = run
        self.now = now
        self.primary = name == "primary"
        self.out = RegistryRemovalReport(store=name, dry_run=dry_run)
        self.held: set[tuple[str, str]] = set()
        self.push_times: dict[tuple[str, str], float] = {}

    def _read(self, repository: str = "") -> dict[str, dict[str, StoreBuild]]:
        return read_store(
            Path(self.removal.store_root), repository, push_times=self.push_times
        )

    def _kept(
        self,
        repository: str,
        builds: dict[str, StoreBuild],
        named: set[str],
        as_of: float = 0.0,
    ) -> dict[str, str]:
        held = {digest for repo, digest in self.held if repo == repository and digest}
        if (repository, "") in self.held:
            held = set(builds)
        return why_kept(
            builds,
            named=named,
            held=held,
            newest=self.rule.newest_tags_per_repo,
            keep_days=self.rule.keep_days,
            now=as_of or self.now().timestamp(),
        )

    def _refuse_a_longer_list(
        self, store: dict[str, dict[str, StoreBuild]], approved: Listed
    ) -> None:
        """Work the list out again from this pass's own reading. Only fewer builds than approved may differ."""
        named = in_use_names(_in_use(self.rule, self.run))
        extra = 0
        for repository, builds in store.items():
            kept = self._kept(repository, builds, named, self.removal.list_made_at)
            for digest, build in builds.items():
                if digest in kept:
                    continue
                listed = approved.get((repository, digest))
                if listed is None or not build.tags <= listed:
                    extra += 1
        if extra:
            raise RemovalRefusedError(
                f"the list worked out now has {extra} builds the approved list does not"
            )

    def _why_not(self, repository: str, digest: str, listed: frozenset[str]) -> str:
        """Empty when the build may go now."""
        builds = self._read(repository)[repository]
        build = builds.get(digest)
        if build is None:
            return "not_in_store"
        if not build.tags <= listed:
            return "tag_not_on_list"
        named = in_use_names(_in_use(self.rule, self.run))
        reason = self._kept(repository, builds, named).get(digest)
        if reason:
            return reason
        if self.primary and _serves(
            self.rule.copy_url, repository, digest, self.rule.read_timeout_seconds
        ):
            return "copy_not_removed_first"
        return ""

    def pass_once(self) -> None:
        approved = read_approved_list(self.removal)
        self.held = _read_held(self.removal)
        self.push_times = _read_push_times(self.removal)
        _in_use(self.rule, self.run)
        self.out.free_bytes_before = _free_space(self.removal.space_argv, self.run)
        store = self._read()
        self._refuse_a_longer_list(store, approved)
        present = [k for k in approved if k[1] in store.get(k[0], {})]
        self.out.kept["not_in_store"] += len(approved) - len(present)
        try:
            # Indexes first, so that a platform manifest is judged after the index that names it.
            for repository, digest in sorted(
                present, key=lambda k: (not store[k[0]][k[1]].children, k)
            ):
                why = self._why_not(repository, digest, approved[(repository, digest)])
                if why:
                    self.out.kept[why] += 1
                    continue
                if not self.out.dry_run:
                    _delete(
                        self.removal.delete_url,
                        repository,
                        digest,
                        self.rule.read_timeout_seconds,
                    )
                self.out.removed.append(f"{repository}@{digest}")
        finally:
            if self.out.removed and not self.out.dry_run:
                self._reclaim()

    def _reclaim(self) -> None:
        done = self.run(list(self.removal.reclaim_argv))
        if done.returncode != 0:
            self.out.errors.append(f"garbage collection exit {done.returncode}")
        try:
            self.out.free_bytes_after = _free_space(self.removal.space_argv, self.run)
        except RemovalRefusedError as exc:
            self.out.errors.append(f"after: {exc}")


def remove_approved_images(
    rule: ModelRegistryKeep,
    *,
    run: Run,
    now: Callable[[], datetime],
    dry_run: bool,
) -> RegistryRemovalReport | None:
    """Run the one enabled registry's removal; None when removal is switched off."""
    for name, removal in (("copy", rule.remove_copy), ("primary", rule.remove_primary)):
        if removal is None or not removal.enabled:
            continue
        store = _Pass(name, rule, removal, run, now, dry_run)
        try:
            store.pass_once()
        except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            store.out.refused = (
                str(exc)
                if isinstance(exc, RemovalRefusedError)
                else f"registry unread ({type(exc).__name__})"
            )
            store.out.errors.append(store.out.refused)
        return store.out
    return None


def run_command(
    argv: Sequence[str], *, timeout: float
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            list(argv), capture_output=True, text=True, check=False, timeout=timeout
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        return subprocess.CompletedProcess(list(argv), 127, "", type(exc).__name__)


def utc_now() -> datetime:
    return datetime.now(UTC)


class HandlerRegistryImages:
    """List what the keep rule would let go and, only where enabled, remove approved old builds."""

    def handle(self, request: ModelRegistryImagesRequest) -> ModelRegistryImagesResult:
        errors: list[str] = []
        run = partial(run_command, timeout=request.rule.command_timeout_seconds)
        plan = self._plan(request.rule, run, errors) if request.plan else None
        removal = remove_approved_images(
            request.rule, run=run, now=utc_now, dry_run=request.dry_run
        )
        if removal is not None:
            errors.extend(f"registry removal: {e}"[:300] for e in removal.errors)
        return ModelRegistryImagesResult(
            plan=plan,
            removal=None if removal is None else removal.report(),
            errors=tuple(errors),
        )

    def _plan(
        self, rule: ModelRegistryKeep, run: Run, errors: list[str]
    ) -> dict[str, Any] | None:
        """The listing by tag. It removes nothing, and any read that fails plans nothing."""
        listed = run(list(rule.in_use_argv))
        if listed.returncode != 0:
            errors.append("registry keep: images in use unread")
            return None
        try:
            archived = (
                set(Path(rule.archive_list).read_text(encoding="utf-8").split())
                if rule.archive_list
                else set()
            )
            plan = plan_registry_keep(
                read_registry(rule.primary_url, rule.read_timeout_seconds),
                copy=read_registry(rule.copy_url, rule.read_timeout_seconds),
                in_use=set(listed.stdout.split()),
                archived=archived,
                rule=rule,
                now=utc_now(),
            )
        except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            errors.append(f"registry keep: unread ({type(exc).__name__}): {exc}"[:300])
            return None
        return {
            "remove_from_primary": [t.ref for t in plan.remove_from_primary],
            "remove_from_copy": [t.ref for t in plan.remove_from_copy],
            "kept": plan.kept,
        }
