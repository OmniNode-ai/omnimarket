# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The environment the installed landing controller tick runs under (OMN-27594, shared by OMN-27690)."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path

_ENV_LINE = re.compile(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


def controller_tick_environment(
    env_files: Sequence[str], env: Mapping[str, str]
) -> dict[str, str]:
    """Each named env file that exists (``NAME=value`` lines, ``export`` and quotes allowed, comments skipped), then
    the command's own variables over them."""
    merged: dict[str, str] = {}
    for name in env_files:
        try:
            lines = Path(name).read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            match = _ENV_LINE.match(line)
            if match and not line.lstrip().startswith("#"):
                merged[match.group(1)] = match.group(2).strip("\"'")
    return {**merged, **env}
