# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The running-build proof of every repository a ticket merged into (OMN-28339).

``RunningBuildReader`` reads, for each entry of the closeout overlay, the receipt that
proves the build running now carries that repository's code: the lab-pass receipts, the
commit the running image's labels record, the revisions the lock at that commit pins, or
the revisions the plugin installation record holds. A source that cannot be read is a
reason on the reading, never a guessed receipt; ``repository_holds`` then names every
repository a ticket's merge is not yet proven running in.
"""

from __future__ import annotations

import json
import re
import subprocess
import tomllib
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.runtime_proof_close_rules import GitRevisionContainment
from omnimarket.models.closeout_scope_overlay import (
    EnumRunningReceiptSource,
    ModelCloseoutScopeOverlay,
    ModelPrRepository,
)
from omnimarket.models.runtime_proof.model_runtime_proof_close import (
    EnumRuntimeReceiptKind,
    ModelRuntimeReceipt,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_sources import (
    clone_path,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_repository_merges import (
    RepositoryMergeReader,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_running_image import (
    RunningImageSettingUnreadError,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_running_build import (
    ModelRunningBuildObservation,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.contract_candidate_source import (
    ProtocolCloserRuntimeReceipts,
)

# The labels of the running image this reader reads.
_RUNTIME_BASE_LABEL = "com.omninode.dev_build.runtime_base"
_IMAGE_REVISION_LABEL = "org.opencontainers.image.revision"
_BUILD_SOURCE_LABEL = "com.omninode.build_source"
_VCS_REF_LABEL = "com.omninode.omnimarket_vcs_ref"
# The repository whose build the lab receipts are of, for the label naming its commit.
_PRODUCT = "omnimarket"

# A revision is a full lowercase git sha, never an abbreviated one.
_HEX40 = re.compile(r"[0-9a-f]{40}")

# Why an entry is left with no receipt when a source of one could not be read.
_LABELS_UNREAD = "the labels of the running image were not read"
_NO_AGREED_BASE = "the labels of the running image record no agreed runtime base commit"
_NOT_RELEASE = "the running image was not built from releases"
_LAB_UNREAD = "the lab-pass receipts were not read"
_NO_RECORD = "no plugin installation record"
_RECORD_UNREAD = "the plugin installation record was not read"


# Answers the running image's labels alone, or the observation of every expected workload, which carries them.
ImageReader = Callable[[], Mapping[str, str] | ModelRunningBuildObservation | None]


def _git(clone: Path, *args: str) -> str | None:
    """The command's stdout, or None when it failed, timed out or could not run."""
    try:
        done = RepositoryMergeReader.run_git(clone, *args)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


def runtime_base_commit(labels: Mapping[str, str]) -> str | None:
    """The commit the running image records, when its two labels agree on one.

    The build label ends in the commit after a dash; the image revision label must
    name the same one, or the labels record no agreed base commit.
    """
    tail = labels.get(_RUNTIME_BASE_LABEL, "").rsplit("-", 1)[-1]
    if not _HEX40.fullmatch(tail) or labels.get(_IMAGE_REVISION_LABEL) != tail:
        return None
    return tail


def with_declared_sources(
    overlay: ModelCloseoutScopeOverlay, declared: Mapping[str, Mapping[str, str]]
) -> ModelCloseoutScopeOverlay:
    """The overlay with each entry that sets no receipt source given the declared one."""
    entries = [
        entry
        if entry.running_receipt is not None or entry.name not in declared
        else ModelPrRepository.model_validate(
            {**entry.model_dump(), **declared[entry.name]}
        )
        for entry in overlay.pr_repositories
    ]
    return overlay.model_copy(update={"pr_repositories": entries})


class ModelRunningReading(BaseModel):
    """What the build running now proved: each receipt names its own repository."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    receipts: tuple[ModelRuntimeReceipt, ...] = ()
    # Repository name -> why it has no receipt of the running build.
    reasons: dict[str, str] = Field(default_factory=dict)
    # Repository name -> the unread setting that keeps it unproven, whatever receipts it has.
    unread_settings: dict[str, str] = Field(default_factory=dict)
    # The expected workloads as observed; None when the image reader bound gives labels alone, or none is bound.
    observation: ModelRunningBuildObservation | None = None


class _ImageLabels:
    """The running image's labels, read at most once per ``read`` call."""

    def __init__(self, reader: ImageReader | None) -> None:
        self._reader = reader
        self.observation: ModelRunningBuildObservation | None = None
        self._labels: Mapping[str, str] | None = None
        self._read = False
        # What a reader that names why it read nothing said, after the plain sentence.
        self.unread = _LABELS_UNREAD
        # Set when the reader read nothing because a setting of it was not read.
        self.unread_setting = ""

    def read(self) -> Mapping[str, str] | None:
        """The labels; None when there is no reader, or the read failed or said None."""
        if not self._read:
            self._read = True
            if self._reader is not None:
                try:
                    got = self._reader()
                    self.observation = (
                        got if isinstance(got, ModelRunningBuildObservation) else None
                    )
                    self._labels = (
                        got.labels
                        if isinstance(got, ModelRunningBuildObservation)
                        else got
                    )
                except (OSError, ValueError, LookupError, RuntimeError) as exc:
                    self.unread = f"{_LABELS_UNREAD}: {exc}"
                    self.observation = ModelRunningBuildObservation(unread=self.unread)
                    if isinstance(exc, RunningImageSettingUnreadError):
                        self.unread_setting = self.unread
        return self._labels


class _LabReceipts:
    """The lab-pass receipts, read at most once per ``read`` call."""

    def __init__(self, reader: ProtocolCloserRuntimeReceipts | None) -> None:
        self._reader = reader
        self._receipts: tuple[ModelRuntimeReceipt, ...] | None = None
        self._read = False

    def read(self) -> tuple[ModelRuntimeReceipt, ...] | None:
        """The receipts, or None when there is no reader or it answered None."""
        if not self._read:
            self._read = True
            if self._reader is not None:
                self._receipts = self._reader.read()
        return self._receipts


class RunningBuildReader:
    """The receipts of the build that is running now, from the sources the overlay names.

    Each entry of the overlay's repositories says in ``running_receipt`` where its
    receipt is read from; the reader reads each source at most once per call and
    answers with every receipt found and, per repository, why it was left with none.
    Every receipt is a passing one naming its repository, so ``repository_holds`` can
    check a merge against the receipt of the repository it merged into.
    """

    def __init__(
        self,
        home: Path,
        overlay: ModelCloseoutScopeOverlay,
        *,
        lab_pass: ProtocolCloserRuntimeReceipts | None,
        image_labels: ImageReader | None = None,
        plugin_record: Path | None = None,
    ) -> None:
        self._home = home
        self._overlay = overlay
        self.lab_pass = lab_pass
        self.image_labels = image_labels
        self.plugin_record = plugin_record

    def read(self) -> ModelRunningReading:
        """Every entry's receipts of the running build, and why the rest name none."""
        receipts: list[ModelRuntimeReceipt] = []
        reasons: dict[str, str] = {}
        unread_settings: dict[str, str] = {}
        labels = _ImageLabels(self.image_labels)
        lab = _LabReceipts(self.lab_pass)
        for entry in self._overlay.pr_repositories:
            found, reason = self._receipts_of_entry(entry, labels, lab)
            receipts.extend(found)
            if not found and reason:
                reasons[entry.name] = reason
            # The running image speaks for one repository: a lab pass cannot stand in for its unread setting.
            if (
                entry.name == _PRODUCT
                and entry.running_receipt is EnumRunningReceiptSource.LAB_PASS
                and labels.unread_setting
            ):
                unread_settings[entry.name] = labels.unread_setting
        return ModelRunningReading(
            receipts=tuple(receipts),
            reasons=reasons,
            unread_settings=unread_settings,
            observation=labels.observation,
        )

    def _receipts_of_entry(
        self, entry: ModelPrRepository, labels: _ImageLabels, lab: _LabReceipts
    ) -> tuple[list[ModelRuntimeReceipt], str]:
        """The entry's receipts and the reason it was left with none."""
        source = entry.running_receipt
        if source is None or source is EnumRunningReceiptSource.EXCUSED:
            return [], ""
        if source is EnumRunningReceiptSource.LAB_PASS:
            return self._lab_receipts(entry, labels, lab)
        if source is EnumRunningReceiptSource.RUNTIME_BASE_LABEL:
            return self._base_receipt(entry.name, labels)
        if source is EnumRunningReceiptSource.LOCK_PIN:
            return self._lock_receipts(entry, labels)
        return self._plugin_receipts(entry)

    def _receipt(
        self,
        repository: str,
        revision: str,
        kind: EnumRuntimeReceiptKind = EnumRuntimeReceiptKind.RUNNING_BUILD,
    ) -> ModelRuntimeReceipt:
        return ModelRuntimeReceipt(
            kind=kind, passed=True, revision=revision, repository=repository
        )

    def _lab_receipts(
        self, entry: ModelPrRepository, labels: _ImageLabels, lab: _LabReceipts
    ) -> tuple[list[ModelRuntimeReceipt], str]:
        """The lab-pass receipts of this entry, and the image's commit when it names one."""
        found: list[ModelRuntimeReceipt] = []
        unread = False
        read = lab.read()
        if read is None:
            unread = True
        else:
            for receipt in read:
                if receipt.repository and receipt.repository != entry.name:
                    continue  # a receipt of another repository is not this entry's
                found.append(
                    receipt
                    if receipt.repository
                    else receipt.model_copy(update={"repository": entry.name})
                )
        image = labels.read()
        ref = image.get(_VCS_REF_LABEL, "") if image is not None else ""
        if entry.name == _PRODUCT and ref:
            found.append(self._receipt(entry.name, ref))
        if not found and unread:
            return [], _LAB_UNREAD
        if not found and image is None and entry.name == _PRODUCT:
            return [], labels.unread
        return found, ""

    def _base_receipt(
        self, repository: str, labels: _ImageLabels
    ) -> tuple[list[ModelRuntimeReceipt], str]:
        """One receipt at the commit the running image records, when its labels agree."""
        image = labels.read()
        if image is None:
            return [], labels.unread
        commit = runtime_base_commit(image)
        if commit is None:
            return [], _NO_AGREED_BASE
        return [self._receipt(repository, commit)], ""

    def _lock_receipts(
        self, entry: ModelPrRepository, labels: _ImageLabels
    ) -> tuple[list[ModelRuntimeReceipt], str]:
        """The receipt at the revision the running build's lock pins this entry to.

        The lock is read out of the running commit itself, out of the clone of the
        entry whose receipt the base label is, and out of no other checkout.
        """
        image = labels.read()
        if image is None:
            return [], labels.unread
        if image.get(_BUILD_SOURCE_LABEL) != "release":
            return [], _NOT_RELEASE
        commit = runtime_base_commit(image)
        if commit is None:
            return [], _NO_AGREED_BASE
        infra = next(
            (
                candidate
                for candidate in self._overlay.pr_repositories
                if candidate.running_receipt
                is EnumRunningReceiptSource.RUNTIME_BASE_LABEL
            ),
            None,
        )
        if infra is None:
            return [], "no entry of the overlay names the clone the lock is read from"
        lock = _git(clone_path(self._home, infra), "show", f"{commit}:uv.lock")
        if lock is None:
            return [], f"the uv.lock of the running build at {commit} was not read"
        try:
            document = tomllib.loads(lock)
        except tomllib.TOMLDecodeError:
            return [], f"the uv.lock of the running build at {commit} is not TOML"
        return self._pinned_receipts(entry, document)

    def _pinned_receipts(
        self, entry: ModelPrRepository, document: dict[str, Any]
    ) -> tuple[list[ModelRuntimeReceipt], str]:
        """The receipt at the revision the lock pins the entry's package to."""
        wanted = entry.name.replace("_", "-")
        packages = document.get("package")
        rows = packages if isinstance(packages, list) else []
        pinned = next(
            (
                row
                for row in rows
                if isinstance(row, dict) and row.get("name") == wanted
            ),
            None,
        )
        if pinned is None:
            return [], f"the lock of the running build records no {wanted} package"
        source = pinned.get("source")
        git_url = source.get("git") if isinstance(source, dict) else None
        if isinstance(git_url, str):
            return self._git_pin_receipt(entry.name, wanted, git_url)
        registry = source.get("registry") if isinstance(source, dict) else None
        if isinstance(registry, str):
            return self._registry_pin_receipt(entry, wanted, pinned.get("version"))
        return [], f"the lock of the running build pins {wanted} to an unread source"

    def _git_pin_receipt(
        self, repository: str, wanted: str, url: str
    ) -> tuple[list[ModelRuntimeReceipt], str]:
        """The receipt at the commit a git source pins, when it names a tag and a sha."""
        base, _, fragment = url.partition("#")
        query = base.partition("?")[2]
        tagged = any(field.split("=", 1)[0] == "tag" for field in query.split("&"))
        if tagged and _HEX40.fullmatch(fragment):
            return [self._receipt(repository, fragment)], ""
        return [], (
            f"the lock of the running build pins {wanted} to {url}, "
            "which names no tagged revision"
        )

    def _registry_pin_receipt(
        self, entry: ModelPrRepository, wanted: str, version: object
    ) -> tuple[list[ModelRuntimeReceipt], str]:
        """The receipt at the release tag of the locked version, when the clone has it."""
        if not isinstance(version, str) or not version:
            return [], f"the lock of the running build records no version of {wanted}"
        tag = f"v{version}"
        sha = _git(
            clone_path(self._home, entry),
            "rev-parse",
            "--verify",
            "--quiet",
            f"refs/tags/{tag}^{{commit}}",
        )
        if sha is None:
            return [], f"no release tag {tag} for the locked version"
        return [self._receipt(entry.name, sha.strip())], ""

    def _plugin_receipts(
        self, entry: ModelPrRepository
    ) -> tuple[list[ModelRuntimeReceipt], str]:
        """One receipt per revision the plugin installation record holds for the entry."""
        if self.plugin_record is None or not self.plugin_record.is_file():
            return [], _NO_RECORD
        try:
            raw: object = json.loads(self.plugin_record.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return [], _RECORD_UNREAD
        plugins = raw.get("plugins") if isinstance(raw, dict) else None
        if not isinstance(plugins, dict):
            return [], _RECORD_UNREAD
        holds_none = (
            f"the plugin installation record holds no revision of {entry.plugin_id}"
        )
        rows = plugins.get(entry.plugin_id)
        if not isinstance(rows, list):
            return [], holds_none
        shas = [
            sha
            for row in rows
            if isinstance(row, dict)
            and isinstance(sha := row.get("gitCommitSha"), str)
            and sha
        ]
        if not shas:
            return [], holds_none
        return (
            [
                self._receipt(entry.name, sha, EnumRuntimeReceiptKind.INSTALLED_PLUGIN)
                for sha in shas
            ],
            "",
        )


def repository_holds(
    merges: Mapping[str, tuple[str, str]],
    overlay: ModelCloseoutScopeOverlay,
    reading: ModelRunningReading,
) -> tuple[str, ...]:
    """One hold line per repository whose merge the running build does not prove.

    ``merges`` maps a repository's name to its clone and the ticket's newest merge
    there; the lines come in that order. A repository is proven when a passing receipt
    of its own (of the lab's unnamed one, for a lab-pass entry) is at a revision that
    contains the merge; a verifier check is never proof of running.
    """
    entries = {entry.name: entry for entry in overlay.pr_repositories}
    holds: list[str] = []
    for name, (clone, sha) in merges.items():
        entry = entries.get(name)
        if entry is None or entry.running_receipt is None:
            holds.append(f"{name}: no source of a running receipt is set on its entry")
            continue
        if entry.running_receipt is EnumRunningReceiptSource.EXCUSED:
            continue
        if name in reading.unread_settings:
            holds.append(
                f"{name}: the running build is not read for merge {sha[:12]} "
                f"({reading.unread_settings[name]})"
            )
            continue
        candidates = [
            receipt
            for receipt in reading.receipts
            if receipt.passed
            and receipt.kind is not EnumRuntimeReceiptKind.DOD_VERIFY_PASS
            and (
                receipt.repository == name
                or (
                    entry.running_receipt is EnumRunningReceiptSource.LAB_PASS
                    and not receipt.repository
                )
            )
        ]
        if not candidates:
            holds.append(
                f"{name}: no receipt of the running build for merge {sha[:12]} "
                f"({reading.reasons.get(name, 'none was read')})"
            )
            continue
        answers = [
            GitRevisionContainment(clone).contains(
                change_sha=sha, revision=receipt.revision
            )
            for receipt in candidates
        ]
        if any(answer is True for answer in answers):
            continue
        if any(answer is None for answer in answers):
            holds.append(
                f"{name}: whether the running revision contains merge {sha[:12]} "
                "could not be read"
            )
            continue
        holds.append(
            f"{name}: the running revision {candidates[0].revision[:12]} "
            f"lacks merge {sha[:12]}"
        )
    return tuple(holds)


__all__ = [
    "ImageReader",
    "ModelRunningReading",
    "RunningBuildReader",
    "repository_holds",
    "with_declared_sources",
]
