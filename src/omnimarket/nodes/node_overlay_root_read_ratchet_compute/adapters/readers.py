# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""File readers of the overlay root read ratchet (OMN-27463): the scan of ``src/`` and the ceiling files.

The names are spelled in pieces so this module never matches its own scan.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

_NAMES = (
    "OVERLA" + "YS_CLONE",
    "ONEX_SKILL_OVERLAY" + "_ROOTS",
    "overlay" + "_roots",
    "node_overlay" + "_reader",
    "node_overlay_resolved" + "_roots",
    "overlay" + "_keys",
)
_READS_A_ROOT = re.compile("|".join(_NAMES))
_SCAN_DIR = "src"


def read_text(path: Path, load: Callable[[Path], str] = Path.read_text) -> str:
    """The text of ``path``; the one place the files are read."""
    return load(path)


def find_overlay_root_readers(root: Path) -> tuple[str, ...]:
    """Sorted repo-relative paths of the python files under ``src/`` that name an overlay root or its resolver."""
    found: list[str] = []
    for path in sorted((root / _SCAN_DIR).rglob("*.py")):
        if _READS_A_ROOT.search(read_text(path)):
            found.append(path.relative_to(root).as_posix())
    return tuple(found)


def read_ceiling(path: Path) -> int:
    """The ceiling: the one non-comment line of the file, an integer."""
    lines = (line.strip() for line in read_text(path).splitlines())
    values = [line for line in lines if line and not line.startswith("#")]
    if len(values) != 1:
        raise ValueError(f"{path}: expected one integer line, found {len(values)}")
    return int(values[0])
