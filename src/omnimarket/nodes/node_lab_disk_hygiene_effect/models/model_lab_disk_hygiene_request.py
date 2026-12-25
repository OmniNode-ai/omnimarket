# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Input of the lab disk hygiene handler (OMN-17427)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class ModelLabDiskHygieneRequest:
    """One Docker hygiene pass on the host this runs on.

    omni_home is the registry whose volume is measured; census is the lane manifest whose
    compose projects and container names are never touched. A deployment overlay may
    supply the census path when the request omits it. dry_run lists the containers that
    would go and runs no prune. tmp_dirs are swept for stale entries this user owns.
    """

    omni_home: Path
    census: Path | None = None
    build_cache_max_gb: float = 10.0
    # The cache size each running dedicated (docker-container) image builder is held to; the deployment overlay may set it.
    # Default from use measured on 2026-12-22: the lab build host's last two active days of builds touched 45 GB (OMN-28172).
    dedicated_builder_cache_max_gb: float = 50.0
    # OMN-28184: three stores measured on 2026-12-22 held 41, 62 and 121 GB. The 24 to 32 images in use on a host are about 35 GB;
    # the rest of the size keeps the last images near for a way back, and an image that is gone comes from the lab registry again.
    cluster_image_store_max_gb: float = 60.0
    image_unused_hours: int = 48
    exited_container_hours: int = 24
    prune_anonymous_volumes: bool = True
    tmp_dirs: tuple[Path, ...] = ()
    tmp_stale_hours: int = 24
    dry_run: bool = False
