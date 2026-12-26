# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Deployment census location for host hygiene."""

import re
from dataclasses import dataclass

# What the engine itself accepts as a volume name: never a flag, a path or two words.
_VOLUME_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]+")


@dataclass(frozen=True, slots=True)
class ModelLabDiskHygieneDeployment:
    """An absolute census path, or one relative to the request's workspace."""

    census_path: str
    dedicated_builder_cache_max_gb: float | None = None
    cluster_image_store_max_gb: float | None = None
    # Volumes nothing declares any more, by name. Each holds only what is fetched again (a downloaded tool cache), and is
    # removed only while no container, running or stopped, names it (OMN-28167). Empty: no volume is removed by name.
    retired_volumes: tuple[str, ...] = ()
    # The build cache's size on this deployment (OMN-28167). Unset: the request's default.
    build_cache_max_gb: float | None = None
    # An unused image a registry answers for may go after this many hours; every other unused image keeps the request's
    # longer bar, since nothing proves it can be fetched again (OMN-28167). Unset: no image is removed early.
    registry_held_image_unused_hours: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.census_path, str) or not self.census_path.strip():
            raise ValueError("census_path must be a nonempty string")
        for name in (
            "dedicated_builder_cache_max_gb",
            "cluster_image_store_max_gb",
            "build_cache_max_gb",
            "registry_held_image_unused_hours",
        ):
            cap = getattr(self, name)
            if cap is not None and (
                isinstance(cap, bool) or not isinstance(cap, (int, float)) or cap <= 0
            ):
                raise ValueError(f"{name} must be above zero")
        volumes = self.retired_volumes
        if not isinstance(volumes, (tuple, list)) or not all(
            isinstance(v, str) and _VOLUME_NAME.fullmatch(v) for v in volumes
        ):
            raise ValueError("retired_volumes must be a list of volume names")
        object.__setattr__(self, "retired_volumes", tuple(volumes))
