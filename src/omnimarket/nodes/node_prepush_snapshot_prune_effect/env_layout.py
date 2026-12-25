# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Where the shared environments live, and the lock a build and a prune share."""

from __future__ import annotations

import fcntl
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Final

ENVS_DIR: Final[str] = "envs"


@contextmanager
def env_lock(env_dir: Path) -> Iterator[None]:
    """Hold the lock of one environment."""
    with env_dir.with_name(f"{env_dir.name}.lock").open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
