# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Deployment census location for host hygiene."""

from dataclasses import dataclass, fields


@dataclass(frozen=True, slots=True)
class ModelRegistryKeep:
    """The image registry's tag keep rule, every value a setting with no default (OMN-28167).

    ``host`` is the one host that reads the registries. ``in_use_argv`` prints one image reference or digest per line for
    everything running; ``archive_list`` is a file of the digests an archive holds (none declared: nothing leaves the copy).
    """

    host: str
    primary_url: str
    copy_url: str
    newest_tags_per_repo: int
    keep_days: float
    in_use_argv: tuple[str, ...]
    read_timeout_seconds: float
    archive_list: str = ""

    def __post_init__(self) -> None:
        for one in fields(self):
            value = getattr(self, one.name)
            if one.name in (
                "newest_tags_per_repo",
                "keep_days",
                "read_timeout_seconds",
            ):
                if isinstance(value, bool) or not value > 0:
                    raise ValueError(f"registry_keep.{one.name} must be above zero")
            elif one.name != "archive_list" and not value:
                raise ValueError(f"registry_keep.{one.name} must be set")
        object.__setattr__(self, "in_use_argv", tuple(self.in_use_argv))


@dataclass(frozen=True, slots=True)
class ModelLabDiskHygieneDeployment:
    """An absolute census path, or one relative to the request's workspace."""

    census_path: str
    dedicated_builder_cache_max_gb: float | None = None
    cluster_image_store_max_gb: float | None = None
    registry_keep: ModelRegistryKeep | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.census_path, str) or not self.census_path.strip():
            raise ValueError("census_path must be a nonempty string")
        for name in ("dedicated_builder_cache_max_gb", "cluster_image_store_max_gb"):
            cap = getattr(self, name)
            if cap is not None and (
                isinstance(cap, bool) or not isinstance(cap, (int, float)) or cap <= 0
            ):
                raise ValueError(f"{name} must be above zero")
