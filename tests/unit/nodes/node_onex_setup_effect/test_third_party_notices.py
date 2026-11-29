# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC13 (OMN-26620): any code copied from an open-source project is MIT,
Apache-2.0 or BSD, keeps its licence header, and is listed with source,
licence and commit in THIRD_PARTY_NOTICES.

The copied-file marker is a comment line matching::

    # Copied from: <project> (<licence>) at <commit-sha>

The test scans every ``.py`` file under the node's source directory for that
marker.  For each file that carries one, the THIRD_PARTY_NOTICES file at the
repo root must contain a matching entry with the file's path, source project,
a licence that is MIT, Apache-2.0 or BSD-*, and a commit hash.

Failure modes:
  AC13-F1  a file has a copied-file marker but no matching notice entry.
  AC13-F2  a notice entry names a licence that is not MIT, Apache-2.0 or BSD.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_NODE_PKG = (
    Path(__file__).resolve().parents[4]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_onex_setup_effect"
)
_REPO_ROOT = Path(__file__).resolve().parents[4]
_NOTICES_PATH = _REPO_ROOT / "THIRD_PARTY_NOTICES"
_MARKER_RE = re.compile(r"#\s*Copied from:\s*(.+)")
_ALLOWED_LICENCES = {"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause"}


def _find_markers(root: Path) -> dict[Path, list[str]]:
    """Return {file: [marker_lines]} for every .py file under *root*."""
    found: dict[Path, list[str]] = {}
    for py in sorted(root.rglob("*.py")):
        markers = []
        for line in py.read_text(errors="replace").splitlines():
            m = _MARKER_RE.search(line)
            if m:
                markers.append(m.group(1).strip())
        if markers:
            found[py] = markers
    return found


def _parse_notices(path: Path) -> list[dict[str, str]]:
    """Parse THIRD_PARTY_NOTICES into a list of entry dicts.

    Each entry is recognised by a ``File:`` line, followed by ``Source:``,
    ``Licence:`` and ``Commit:`` lines (in any order, before the next blank
    line or ``File:`` line).
    """
    if not path.exists():
        return []
    entries: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if line.lower().startswith("file:"):
            if current:
                entries.append(current)
            current = {"file": line.split(":", 1)[1].strip()}
        elif current is not None:
            for key in ("source", "licence", "license", "commit"):
                if line.lower().startswith(key + ":"):
                    current[key.replace("license", "licence")] = line.split(":", 1)[
                        1
                    ].strip()
            if not line:
                entries.append(current)
                current = None
    if current:
        entries.append(current)
    return entries


def _notices_for_file(
    entries: list[dict[str, str]], rel_path: str
) -> list[dict[str, str]]:
    return [e for e in entries if e.get("file") == rel_path]


def test_third_party_notices() -> None:
    """AC13: every copied-file marker has a valid THIRD_PARTY_NOTICES entry."""
    markers = _find_markers(_NODE_PKG)
    if not markers:
        return

    entries = _parse_notices(_NOTICES_PATH)
    problems: list[str] = []

    for filepath, _marker_lines in markers.items():
        rel = str(filepath.relative_to(_REPO_ROOT))
        matching = _notices_for_file(entries, rel)
        if not matching:
            problems.append(
                f"AC13-F1: {rel} has a copied-file marker but no entry in THIRD_PARTY_NOTICES"
            )
            continue
        for entry in matching:
            licence = entry.get("licence", "")
            if licence not in _ALLOWED_LICENCES:
                problems.append(
                    f"AC13-F2: {rel} notice has licence {licence!r}, "
                    f"not one of {sorted(_ALLOWED_LICENCES)}"
                )
            if not entry.get("source"):
                problems.append(f"AC13-F1: {rel} notice is missing Source")
            if not entry.get("commit"):
                problems.append(f"AC13-F1: {rel} notice is missing Commit")

    assert not problems, "\n".join(problems)
