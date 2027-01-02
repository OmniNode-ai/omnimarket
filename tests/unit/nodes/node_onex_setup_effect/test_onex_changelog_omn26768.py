"""onex's release notes live in its own design, so the docs never need a hand edit (OMN-26768 Amendment B9).

The website reads the changelog from onex's export, so a release that ships without
notes, or with notes naming a key or command onex does not have, would put a wrong
page in front of customers with nobody touching the docs. Failure modes:

  G1  the onex version in packages/omninode-onex/pyproject.toml is bumped for a
      release and no changelog entry is written for it;
  G2  a changelog line names a key or command onex does not have, uses a marker
      kind other than key or cmd, or leaves a marker unclosed;
  G3  two entries share a version, or the entries are not newest first, so the
      docs page reads out of order;
  G4  the export the website reads leaves the changelog out;
  G5  a version that /update can offer has no short news, which the release run would
      refuse on the day of the release (OMN-26620 AC232, AC238);
  G6  the committed onex_docs.json, which the website reads, names another newest
      version than the package (OMN-27629 Amendment 13 A5);
  G7  the entry of a version that customers already have is deleted, from the notes
      or from the committed file. The versions are written out here, because a list
      made from the same files would lose the entry with them (OMN-27629 A5).
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

from omnimarket.nodes.node_onex_setup_effect.cli_docs_export import (
    DOCS_EXPORT,
    docs_export,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)

MARKER = re.compile(r"\[\[([a-z]+):([^\[\]]+)\]\]")
ONEX_PYPROJECT = Path("packages", "omninode-onex", "pyproject.toml")
#: Every version released up to 2026-12-29. Add to it; never take one out.
RELEASED = tuple(f"0.0.{patch}" for patch in range(1, 12))


def _onex_version() -> str:
    """The version the next onex release publishes, from its own package file."""
    for folder in Path(__file__).resolve().parents:
        if (folder / ONEX_PYPROJECT).is_file():
            with (folder / ONEX_PYPROJECT).open("rb") as handle:
                return str(tomllib.load(handle)["project"]["version"])
    raise AssertionError(f"no {ONEX_PYPROJECT} above {__file__}")


def _version_key(version: str) -> tuple[int, ...]:
    """0.0.10 sorts after 0.0.9; a .postN fix sorts after its release."""
    return tuple(int(part) for part in re.findall(r"\d+", version))


def _marker_problems(text: str, keys: set[str], commands: set[str]) -> list[str]:
    problems = []
    for kind, name in MARKER.findall(text):
        if kind == "key" and name not in keys:
            problems.append(f"[[key:{name}]] is not a key onex has")
        elif kind == "cmd" and name not in commands:
            problems.append(f"[[cmd:{name}]] is not a command in the / menu")
        elif kind not in {"key", "cmd"}:
            problems.append(f"[[{kind}:{name}]] uses an unknown marker; use key or cmd")
    rest = MARKER.sub("", text)
    if "[[" in rest or "]]" in rest:
        problems.append(f"an unclosed or malformed marker in: {text}")
    return problems


def test_the_release_version_has_notes() -> None:
    """G1: write the notes in tui_design.yaml's changelog before releasing."""
    version = _onex_version()
    written = [entry.version for entry in tui_design().changelog]
    assert version in written, (
        f"onex {version} has no changelog entry; written: {written}"
    )


def test_every_marker_names_a_real_key_or_command() -> None:
    """G2: markers become keys and code on the docs page, so they must be real."""
    design = tui_design()
    keys = {
        key for group in (*design.keys, design.picker_keys) for key, _ in group.rows
    }
    commands = {"/" + " ".join(path) for path in design.customer_commands}
    problems = [
        problem
        for entry in design.changelog
        for text in (entry.summary, *entry.changes)
        for problem in _marker_problems(text, keys, commands)
    ]
    assert problems == []


def test_the_marker_check_catches_each_fault() -> None:
    """G2's own check, on planted faults, so a pass above is not vacuous."""
    keys, commands = {"ctrl+k"}, {"/resume"}
    assert _marker_problems("[[key:ctrl+k]] and [[cmd:/resume]]", keys, commands) == []
    assert _marker_problems("[[key:ctrl+z]]", keys, commands)
    assert _marker_problems("[[cmd:/metering]]", keys, commands)
    assert _marker_problems("[[link:/docs]]", keys, commands)
    assert _marker_problems("[[key:ctrl+k", keys, commands)


def test_versions_are_unique_and_newest_first() -> None:
    """G3: the docs page lists the entries in this order."""
    versions = [entry.version for entry in tui_design().changelog]
    assert len(set(versions)) == len(versions), versions
    assert versions == sorted(versions, key=_version_key, reverse=True), versions


def test_every_version_that_update_offers_has_news() -> None:
    """G5: from 0.0.10 on a release brings the list of its parts, and its news with it."""
    without = [
        entry.version
        for entry in tui_design().changelog
        if _version_key(entry.version) >= (0, 0, 10) and not entry.news
    ]
    assert without == []


def test_the_export_carries_the_changelog() -> None:
    """G4: the website's Changelog page is built from this, with no text of its own."""
    exported = docs_export("0")["changelog"]
    assert exported == [
        {"version": e.version, "summary": e.summary, "changes": list(e.changes)}
        for e in tui_design().changelog
    ]


def _committed() -> dict[str, object]:
    """The file as it is saved in the repository, not a fresh export of the notes."""
    return dict(json.loads(DOCS_EXPORT.read_text(encoding="utf-8")))


def _committed_versions() -> list[str]:
    entries = _committed()["changelog"]
    assert isinstance(entries, list)
    return [str(entry["version"]) for entry in entries]


def test_the_committed_docs_file_names_the_package_version() -> None:
    """G6: run the docs export again after a version bump."""
    version = _onex_version()
    assert _committed()["onex_version"] == version
    assert _committed_versions()[0] == version


def test_every_released_version_keeps_its_entry() -> None:
    """G7."""
    notes = [entry.version for entry in tui_design().changelog]
    assert [version for version in RELEASED if version not in notes] == []
    committed = _committed_versions()
    assert [version for version in RELEASED if version not in committed] == []
