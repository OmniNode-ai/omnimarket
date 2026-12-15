# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC13 (OMN-26620): any code copied from an open-source project is MIT,
Apache-2.0 or BSD, keeps its licence header, and is listed with source,
licence and commit in THIRD_PARTY_NOTICES.

The copied-file marker is a comment line matching::

    # Copied from: <project> (<licence>) at <commit-sha>

The test scans every text file under ``src/`` for that marker.

Checks (both directions):
  AC13-M1  every file with a marker has a matching THIRD_PARTY_NOTICES entry
           with valid licence, source and commit.
  AC13-M2  the licence in the marker matches the licence in the entry.
  AC13-M3  the file keeps the upstream licence header (the word ``License``
           or ``Licence`` appears in a comment within 20 lines of the marker).
  AC13-E1  every THIRD_PARTY_NOTICES ``File:`` entry names a file that exists
           and carries a matching marker and licence header.
  AC13-PC  positive control: a marker and an entry planted in a fixture tree
           under the pytest basetemp pass the same check, and the check fails
           once the fixture's entry is removed, so the real-tree test cannot
           pass only because the scan finds nothing. No false marker is kept in
           ``src/``: no code there was copied (opencode at 4427df587 holds
           neither the spinner frames nor the ASCII fallback).

Allowed licences: MIT, Apache-2.0, BSD-2-Clause, BSD-3-Clause, 0BSD, BSD.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

_REPO_ROOT = Path(__file__).resolve().parents[4]
_MARKER_RE = re.compile(r"#\s*Copied from:\s*(\S+)\s*\(([^)]+)\)\s*at\s*(\S+)")
_LICENCE_RE = re.compile(r"(?:License|Licence)", re.IGNORECASE)
_ALLOWED_LICENCES = {
    "MIT",
    "Apache-2.0",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "0BSD",
    "BSD",
}

_TEXT_EXTENSIONS = frozenset(
    {
        ".py",
        ".yaml",
        ".yml",
        ".toml",
        ".cfg",
        ".ini",
        ".json",
        ".txt",
        ".md",
        ".rst",
        ".sh",
        ".bash",
        ".css",
        ".js",
        ".ts",
        ".html",
        ".xml",
        ".sql",
        ".graphql",
    }
)


def _text_files(root: Path) -> list[Path]:
    """Return every text file under *root* by extension."""
    return sorted(
        p for ext in _TEXT_EXTENSIONS for p in root.rglob(f"*{ext}") if p.is_file()
    )


def _find_markers(root: Path) -> dict[Path, list[tuple[int, str, str, str]]]:
    """Return {file: [(lineno, project, licence, commit)]} for text files."""
    found: dict[Path, list[tuple[int, str, str, str]]] = {}
    for filepath in _text_files(root):
        try:
            lines = filepath.read_text(errors="replace").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        markers: list[tuple[int, str, str, str]] = []
        for i, line in enumerate(lines, 1):
            m = _MARKER_RE.search(line)
            if m:
                markers.append(
                    (i, m.group(1).strip(), m.group(2).strip(), m.group(3).strip())
                )
        if markers:
            found[filepath] = markers
    return found


def _has_licence_header(filepath: Path, marker_lineno: int) -> bool:
    """Check the licence header appears within 20 lines after the marker."""
    try:
        lines = filepath.read_text(errors="replace").splitlines()
    except (OSError, UnicodeDecodeError):
        return False
    start = marker_lineno  # 1-indexed; check lines after the marker
    end = min(marker_lineno + 20, len(lines))
    return any(_LICENCE_RE.search(line) for line in lines[start:end])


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


def _problems(repo_root: Path) -> list[str]:
    """Every AC13 problem in the tree at *repo_root* (its ``src/`` and its
    ``THIRD_PARTY_NOTICES``)."""
    markers = _find_markers(repo_root / "src")
    entries = _parse_notices(repo_root / "THIRD_PARTY_NOTICES")
    entries_by_file: dict[str, list[dict[str, str]]] = {}
    for e in entries:
        entries_by_file.setdefault(e.get("file", ""), []).append(e)

    problems: list[str] = []

    # --- Direction 1: marker → entry (AC13-M1, M2, M3) ---
    for filepath, file_markers in markers.items():
        rel = str(filepath.relative_to(repo_root))
        matching = entries_by_file.get(rel, [])
        if not matching:
            problems.append(
                f"AC13-M1: {rel} has a copied-file marker but no entry in "
                f"THIRD_PARTY_NOTICES"
            )
            continue
        for lineno, _project, marker_licence, _commit in file_markers:
            for entry in matching:
                entry_licence = entry.get("licence", "")
                if entry_licence not in _ALLOWED_LICENCES:
                    problems.append(
                        f"AC13-M1: {rel} notice has licence {entry_licence!r}, "
                        f"not one of {sorted(_ALLOWED_LICENCES)}"
                    )
                if marker_licence not in _ALLOWED_LICENCES:
                    problems.append(
                        f"AC13-M2: {rel}:{lineno} marker names licence "
                        f"{marker_licence!r}, not one of {sorted(_ALLOWED_LICENCES)}"
                    )
                if marker_licence != entry_licence:
                    problems.append(
                        f"AC13-M2: {rel}:{lineno} marker says {marker_licence!r} "
                        f"but the notice says {entry_licence!r}"
                    )
                if not entry.get("source"):
                    problems.append(f"AC13-M1: {rel} notice is missing Source")
                if not entry.get("commit"):
                    problems.append(f"AC13-M1: {rel} notice is missing Commit")
            if not _has_licence_header(filepath, lineno):
                problems.append(
                    f"AC13-M3: {rel}:{lineno} has a copied-file marker but no "
                    f"licence header within 20 lines after it"
                )

    # --- Direction 2: entry → file (AC13-E1) ---
    for entry in entries:
        rel = entry.get("file", "")
        filepath = repo_root / rel
        if not filepath.is_file():
            problems.append(
                f"AC13-E1: THIRD_PARTY_NOTICES lists {rel!r} but the file "
                f"does not exist"
            )
            continue
        file_markers = markers.get(filepath, [])
        if not file_markers:
            problems.append(
                f"AC13-E1: THIRD_PARTY_NOTICES lists {rel!r} but it has no "
                f"copied-file marker"
            )
            continue
        marker_lineno = file_markers[0][0]
        if not _has_licence_header(filepath, marker_lineno):
            problems.append(
                f"AC13-E1: THIRD_PARTY_NOTICES lists {rel!r} but the file has "
                f"no licence header near its marker"
            )

    return problems


def test_third_party_notices() -> None:
    """AC13 on the real tree: every copied-file marker has a valid
    THIRD_PARTY_NOTICES entry, and every entry points to a real file with a
    marker and licence header."""
    problems = _problems(_REPO_ROOT)
    assert not problems, "\n".join(problems)


_DESIGN_REFERENCES_HEADING = "Design references (no code copied)"
_TUI_DESIGN = _REPO_ROOT / "src/omnimarket/nodes/node_onex_setup_effect/tui_design.yaml"
_PROJECT_LICENCE_RE = re.compile(r"\w \(([A-Za-z0-9.\-]+)\)")


def _design_references(notices: str) -> str:
    """The text of the ``Design references (no code copied)`` section, up to
    the next underlined heading, on one line with single spaces."""
    lines = notices.splitlines()
    try:
        start = lines.index(_DESIGN_REFERENCES_HEADING)
    except ValueError:
        return ""
    body: list[str] = []
    for i in range(start + 2, len(lines)):
        if i + 1 < len(lines) and re.fullmatch(r"[-=]{3,}", lines[i + 1].strip()):
            break
        body.append(lines[i])
    return " ".join(" ".join(body).split())


def test_the_design_reference_names_the_spinner_that_ships() -> None:
    """AC13 on the real THIRD_PARTY_NOTICES: what the notices say was taken
    from other projects is true. The design-reference section says only the
    spinner's frame characters were used and no code was copied, so it must
    name the frames and the plain fallback that tui_design.yaml ships, and
    every project it names must carry MIT, Apache-2.0 or BSD."""
    section = _design_references((_REPO_ROOT / "THIRD_PARTY_NOTICES").read_text())
    assert section, f"THIRD_PARTY_NOTICES has no {_DESIGN_REFERENCES_HEADING!r}"
    spinner = yaml.safe_load(_TUI_DESIGN.read_text())["spinner"]
    for key in ("frames", "fallback_frames"):
        shipped = " ".join(spinner[key])
        assert shipped in section, (
            f"THIRD_PARTY_NOTICES names a spinner other than the one "
            f"tui_design.yaml ships: spinner.{key} {shipped!r} is not in "
            f"{section!r}"
        )
    licences = _PROJECT_LICENCE_RE.findall(section)
    assert licences, f"the design reference names no project licence: {section!r}"
    assert set(licences) <= _ALLOWED_LICENCES, (
        f"a referenced project's licence is not one of "
        f"{sorted(_ALLOWED_LICENCES)}: {licences}"
    )


_PLANTED_FILE = "src/planted/spinner.yaml"
_PLANTED_SHA = "0" * 40


def _planted_tree(root: Path, *, with_entry: bool = True) -> Path:
    """A fixture tree under the pytest basetemp: one file with a planted
    copied-file marker and MIT header, and (unless ``with_entry`` is False) its
    THIRD_PARTY_NOTICES entry."""
    planted = root / _PLANTED_FILE
    planted.parent.mkdir(parents=True)
    planted.write_text(
        f"# Copied from: example (MIT) at {_PLANTED_SHA}\n"
        "# MIT License, Copyright (c) example contributors\n"
        "frames: [a, b]\n"
    )
    notices = "Third-party notices\n\n"
    if with_entry:
        notices += (
            f"File: {_PLANTED_FILE}\nSource: example\nLicence: MIT\n"
            f"Commit: {_PLANTED_SHA}\n"
        )
    (root / "THIRD_PARTY_NOTICES").write_text(notices)
    return root


def test_a_planted_marker_with_its_entry_passes(tmp_path: Path) -> None:
    """AC13-PC: the check finds the planted marker and accepts its entry."""
    root = _planted_tree(tmp_path)
    assert list(_find_markers(root / "src")) == [root / _PLANTED_FILE]
    assert _problems(root) == []


def test_a_planted_marker_without_its_entry_fails(tmp_path: Path) -> None:
    """AC13-PC: removing the fixture's entry makes the check fail (AC13-M1)."""
    root = _planted_tree(tmp_path, with_entry=False)
    problems = _problems(root)
    assert any(p.startswith("AC13-M1") and _PLANTED_FILE in p for p in problems), (
        problems
    )


# A 2026-12-15 review found that only the missing-entry branch had a failing fixture;
# these two plant the other two ways AC13's falsifier says a copied file must fail.


def _planted_variant(root: Path, *, licence: str, header: bool) -> Path:
    """A planted copied file and its full notice entry, with the licence named and
    the licence header present or not."""
    planted = root / _PLANTED_FILE
    planted.parent.mkdir(parents=True)
    head = (
        f"# {licence} License, Copyright (c) example contributors\n" if header else ""
    )
    planted.write_text(
        f"# Copied from: example ({licence}) at {_PLANTED_SHA}\n{head}frames: [a, b]\n"
    )
    (root / "THIRD_PARTY_NOTICES").write_text(
        "Third-party notices\n\n"
        f"File: {_PLANTED_FILE}\nSource: example\nLicence: {licence}\n"
        f"Commit: {_PLANTED_SHA}\n"
    )
    return root


def test_a_planted_copy_without_its_licence_header_fails(tmp_path: Path) -> None:
    """AC13: a copied file listed in full but with no licence header fails (AC13-M3)."""
    root = _planted_variant(tmp_path, licence="MIT", header=False)
    problems = _problems(root)
    assert any(p.startswith("AC13-M3") and _PLANTED_FILE in p for p in problems), (
        problems
    )


def test_a_planted_copy_under_another_licence_fails(tmp_path: Path) -> None:
    """AC13: a copied file listed in full, header kept, under GPL-3.0 fails (AC13-M1, M2)."""
    root = _planted_variant(tmp_path, licence="GPL-3.0", header=True)
    problems = _problems(root)
    assert any("GPL-3.0" in p and _PLANTED_FILE in p for p in problems), problems
