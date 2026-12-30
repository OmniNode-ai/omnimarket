# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Deployment census location for host hygiene."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ModelLabDiskHygieneDeployment:
    """An absolute census path, or one relative to the request's workspace."""

    census_path: str
    dedicated_builder_cache_max_gb: float | None = None
    cluster_image_store_max_gb: float | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.census_path, str) or not self.census_path.strip():
            raise ValueError("census_path must be a nonempty string")
        for name in ("dedicated_builder_cache_max_gb", "cluster_image_store_max_gb"):
            cap = getattr(self, name)
            if cap is not None and (
                isinstance(cap, bool) or not isinstance(cap, (int, float)) or cap <= 0
            ):
                raise ValueError(f"{name} must be above zero")
