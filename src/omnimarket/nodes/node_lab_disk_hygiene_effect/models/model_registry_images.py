# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Input and output of the registry image handler (OMN-28167)."""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from typing import Any


@dataclass(frozen=True, slots=True)
class ModelRegistryStoreRemoval:
    """Removal from one registry. ``enabled`` is off unless the deployment says ``true``.

    ``approved_list`` is the exact list that was shown and accepted: tab-separated with a header naming ``repository``,
    ``manifest_digest`` and ``tags``; ``approved_sha256`` pins its bytes. ``store_root`` is the folder of this registry's
    files on this host. ``space_argv`` prints the store's free bytes. ``reclaim_argv`` runs the registry's garbage
    collection; it is never given ``--delete-untagged``.
    """

    delete_url: str
    store_root: str
    approved_list: str
    approved_sha256: str
    space_argv: tuple[str, ...]
    reclaim_argv: tuple[str, ...]
    enabled: bool = False
    # Builds whose use could not be read when the list was made, in the same shape (a line may also be a whole repository).
    # They stay. Empty: none declared.
    held_list: str = ""
    # For a copy, whose file times are sync times: the primary's push times, tab-separated with a header naming
    # ``repository``, ``manifest_digest`` and ``pushed`` (seconds since 1970).
    push_times_file: str = ""
    # When the approved list was made (seconds since 1970). The list is then worked out again as of that time, so a build
    # that has only aged past the bar since is no difference; it is still not on the list and stays. 0: as of now.
    list_made_at: float = 0.0

    def __post_init__(self) -> None:
        if not isinstance(self.enabled, bool):
            raise ValueError("registry removal enabled must be true or false")
        for name in (
            "delete_url",
            "store_root",
            "approved_list",
            "approved_sha256",
            "space_argv",
            "reclaim_argv",
        ):
            if not getattr(self, name):
                raise ValueError(f"registry removal {name} must be set")
        if "--delete-untagged" in self.reclaim_argv:
            raise ValueError("registry removal reclaim_argv must not delete untagged")


@dataclass(frozen=True, slots=True)
class ModelRegistryKeep:
    """The image registry's tag keep rule, every value a setting with no default.

    ``in_use_argv`` prints one image reference or digest per line for everything running or kept for a way back;
    ``archive_list`` is a file of the digests an archive holds (none declared: nothing leaves the copy).
    """

    primary_url: str
    copy_url: str
    newest_tags_per_repo: int
    keep_days: float
    in_use_argv: tuple[str, ...]
    read_timeout_seconds: float
    # How long one declared command (in use, free space, garbage collection) may run.
    command_timeout_seconds: float
    archive_list: str = ""
    # Removal, by registry. Absent: nothing is ever removed. At most one of the two is enabled at a time, so the
    # second registry starts only after a person read the first one's result.
    remove_copy: ModelRegistryStoreRemoval | None = None
    remove_primary: ModelRegistryStoreRemoval | None = None

    def __post_init__(self) -> None:
        enabled = [
            r for r in (self.remove_copy, self.remove_primary) if r and r.enabled
        ]
        if len(enabled) > 1:
            raise ValueError("registry_keep: enable removal on one registry at a time")
        for one in fields(self):
            if one.name in ("remove_copy", "remove_primary", "archive_list"):
                continue
            value = getattr(self, one.name)
            if one.name in (
                "newest_tags_per_repo",
                "keep_days",
                "read_timeout_seconds",
                "command_timeout_seconds",
            ):
                if isinstance(value, bool) or not value > 0:
                    raise ValueError(f"registry_keep.{one.name} must be above zero")
            elif not value:
                raise ValueError(f"registry_keep.{one.name} must be set")


@dataclass(frozen=True, slots=True)
class ModelRegistryImagesRequest:
    """One reading of the two registries. ``plan`` adds the tag listing; the removal step runs only where enabled."""

    rule: ModelRegistryKeep
    plan: bool = True
    dry_run: bool = False


@dataclass(frozen=True, slots=True)
class ModelRegistryImagesResult:
    """``plan`` is what could go by tag and why the rest stays; ``removal`` is None when removal is switched off."""

    plan: dict[str, Any] | None = None
    removal: dict[str, Any] | None = None
    errors: tuple[str, ...] = field(default_factory=tuple)
