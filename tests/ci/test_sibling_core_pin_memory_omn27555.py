# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27555: a core pin move is refused when the omnimemory pin cannot resolve with it.

omnimarket pins ``omnibase-core`` and ``omninode-memory`` (omnimemory) each to a
dev merge tag in ``[tool.uv.sources]``, and uv honours a git dependency's own
sources. An omnimemory dev tag locks exactly one omnibase-core tag; when
omnimarket moves its core tag and leaves omnimemory on a tag that locks another,
uv refuses the head with "Requirements contain conflicting URLs for package
omnibase-core" (omnimarket#7727 stayed red 26 hours on exactly that, because
nothing moves the omnimemory pin with the core pin).

``MEMORY_CORE_TAGS`` records each omnimemory dev tag this repository has pinned
or may pin next, and the core tag that tag's pyproject.toml pins, spelled here
so the check runs without reading another clone. A core move therefore has to
move the omnimemory pin to a row that names the new core tag, in the same change.

The sibling pin pair test for omnibase_infra (OMN-17427) is the exemplar; this
file is the same shape for the second declared sibling.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]

# omnimemory dev merge tag sha12 -> the omnibase-core dev merge tag its
# pyproject.toml [tool.uv.sources] pins.
MEMORY_CORE_TAGS: tuple[tuple[str, str], ...] = (
    ("db14a337f1ab", "dev-20261120075721-2a9efbda3548"),
    ("83d95419c354", "dev-20261129034636-6b3bad5d9476"),
    ("f30683f19eb5", "dev-20261206152635-2c741fd4bdc5"),
    ("09830d9ac799", "dev-20261208172827-e5ce777be567"),
    ("b9605426d142", "dev-20261208172827-e5ce777be567"),
    ("dcb24b4d17f6", "dev-20261213081718-8dc4baccc994"),
    ("e5760e8df0f5", "dev-20261219161842-18a7f14ef3f6"),
    ("59b18477be54", "dev-20261221092308-c0b38edbe005"),
    ("2226417de017", "dev-20261221092308-c0b38edbe005"),
    ("f8d86809fb51", "dev-20261225082526-7225d4e68f40"),
    ("be2fb1d4653a", "dev-20261229235805-4deb63acedea"),
)

_TAG = re.compile(r"^dev-[0-9]{14}-(?P<sha12>[0-9a-f]{12})$")


def memory_core_conflict(memory_tag: str, core_tag: str) -> str | None:
    """Why ``core_tag`` cannot resolve beside omnimemory ``memory_tag``, or None."""
    match = _TAG.match(memory_tag)
    if match is None:
        return f"omninode-memory tag {memory_tag!r} is not a dev merge tag"
    recorded = dict(MEMORY_CORE_TAGS)
    memory_core = recorded.get(match["sha12"])
    if memory_core is None:
        return (
            f"omnimemory {match['sha12']} has no recorded core tag; add its "
            "pyproject.toml omnibase-core tag to MEMORY_CORE_TAGS"
        )
    if memory_core != core_tag:
        return (
            f"omnimemory {match['sha12']} pins omnibase-core {memory_core}, "
            f"omnimarket pins {core_tag}; move both pins in one change"
        )
    return None


def sibling_pin_conflicts(pyproject_text: str) -> list[str]:
    """Every declared sibling the pyproject's core pin cannot resolve with."""
    sources = tomllib.loads(pyproject_text)["tool"]["uv"]["sources"]
    conflict = memory_core_conflict(
        str(sources["omninode-memory"]["tag"]), str(sources["omnibase-core"]["tag"])
    )
    return [conflict] if conflict else []


def _pyproject_text() -> str:
    return (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")


def _moved_core(text: str, new_tag: str) -> str:
    sources = tomllib.loads(text)["tool"]["uv"]["sources"]
    old = str(sources["omnibase-core"]["tag"])
    assert text.count(old) >= 1
    return text.replace(f'tag = "{old}"', f'tag = "{new_tag}"')


def test_sibling_pin_resolves() -> None:
    """The committed core pin and the committed omnimemory pin resolve together."""
    assert sibling_pin_conflicts(_pyproject_text()) == []


def test_sibling_pin_resolves_names_a_resolving_pair() -> None:
    """Positive control: recorded omnimemory 09830d9ac799 resolves with its own core tag."""
    assert (
        memory_core_conflict(
            "dev-20261209104941-09830d9ac799", "dev-20261208172827-e5ce777be567"
        )
        is None
    )


def test_sibling_pin_lock_matches_pyproject() -> None:
    """uv.lock holds the omnimemory tag pyproject.toml names."""
    lock = tomllib.loads((REPO_ROOT / "uv.lock").read_text(encoding="utf-8"))
    entries = [p for p in lock["package"] if p["name"] == "omninode-memory"]
    assert len(entries) == 1
    tag = tomllib.loads(_pyproject_text())["tool"]["uv"]["sources"]["omninode-memory"][
        "tag"
    ]
    assert f"?tag={tag}#" in entries[0]["source"]["git"]


def test_sibling_pin_negative_control() -> None:
    """A core move the omnimemory pin cannot follow is refused by the check.

    Removing ``sibling_pin_conflicts`` (or making it return ``[]``) turns this
    test red: it moves only the core pin to a tag no recorded omnimemory row
    locks, and to one recorded row that names a different core tag.
    """
    text = _pyproject_text()
    unrecorded = _moved_core(text, "dev-20261299000000-000000000000")
    failures = sibling_pin_conflicts(unrecorded)
    assert len(failures) == 1
    assert "move both pins in one change" in failures[0]
    other = _moved_core(text, "dev-20261208172827-e5ce777be567")
    assert len(sibling_pin_conflicts(other)) == 1
    unknown_sibling = text.replace(
        "dev-20261230024311-be2fb1d4653a", "dev-20261214164137-ffffffffffff"
    )
    assert "no recorded core tag" in sibling_pin_conflicts(unknown_sibling)[0]


def test_sibling_pin_refusal_clause_exercised() -> None:
    """The refusal clause: an unresolvable core move yields exactly one conflict.

    Making ``sibling_pin_conflicts`` return ``[]`` turns this red, while the
    committed pair and the resolving pair both stay conflict-free.
    """
    text = _pyproject_text()
    assert sibling_pin_conflicts(text) == []
    moved = _moved_core(text, "dev-20261299000000-000000000000")
    conflicts = sibling_pin_conflicts(moved)
    assert len(conflicts) == 1
    assert "dev-20261299000000-000000000000" in conflicts[0]


# Every REQUIRED row of .github/required-checks.yaml at the merge base of
# OMN-27555, as (context name, branch or None for both). A change may add a row;
# it may not drop or rename one without the branch-protection migration, which
# edits this list in the same change.
REQUIRED_AT_MERGE_BASE: tuple[tuple[str, str | None], ...] = (
    ("JS Toolchain Hermetic (OMN-18012)", "dev"),
    ("Latest Core Smoke", "dev"),
    ("Installed Wheel Imports", "dev"),
    ("CI Summary", None),
    ("zone-filter / Zone Filter (docs-only check)", "main"),
    ("Contract Compliance Check", "main"),
    ("lint", "main"),
    ("Runtime Sweep", "main"),
    ("Dependency Health Gate", "main"),
    ("Dep Provenance Gate", "dev"),
    ("deploy-gate / deploy-gate", "main"),
    ("dispatcher-route-coverage", "dev"),
    ("call / validate-docs", None),
    ("Canonical Inference Gate", "dev"),
    ("contract-validation", "main"),
    ("imperative-contract-guard / Imperative Contract Guard", None),
    ("internal-sibling-pins / Internal Sibling Pins", None),
    ("Omni Standards Gate", None),
    ("No Faked Boundary Gate", "dev"),
    ("PR Arch Review Gate", None),
    ("Resolve Bot Token", None),
    ("Architectural Compliance Lint", None),
    ("CI Naming Convention", None),
    ("Legacy Compatibility Check", None),
    ("Ecosystem Integration Validation", None),
    ("Repository Structure Validation", None),
    ("pr-title / check-title", "dev"),
    ("Precommit Fail-Loud Gate", "dev"),
    ("Projection Exposure Drift Gate", "dev"),
    ("Leaked Literals Gate", None),
    ("Stale TODO Gate", None),
    ("Wire Compatibility Gate", "dev"),
    ("Customer Path Boundary (OMN-18012)", "dev"),
    ("state-coverage-gate", "dev"),
    ("URL Authority Gate", "dev"),
    ("Enforce validator-requirements.yaml (OMN-13291)", "dev"),
    ("main-target-guard", None),
    ("non-dev-base-guard", "dev"),
    ("call-reject-skip-token / scan / reject-skip-gate-token", "main"),
    ("node-drift-gate", "main"),
    ("required-check-skip-guard / check-skip-vectors", None),
)


def _required_rows() -> set[tuple[str, str | None]]:
    manifest = yaml.safe_load(
        (REPO_ROOT / ".github" / "required-checks.yaml").read_text(encoding="utf-8")
    )
    return {
        (gate["name"], gate.get("branch"))
        for gate in manifest["gates"]
        if gate["mode"] == "REQUIRED"
    }


def test_required_checks_not_weakened() -> None:
    """The declared required checks list every check the merge base listed."""
    missing = set(REQUIRED_AT_MERGE_BASE) - _required_rows()
    assert not missing, (
        f"required checks dropped or weakened: {sorted(map(str, missing))}"
    )


def test_required_checks_not_weakened_negative_control() -> None:
    """Dropping one row from the live set is seen as a missing check."""
    live = _required_rows()
    dropped = next(iter(sorted(live, key=str)))
    assert dropped in set(REQUIRED_AT_MERGE_BASE)
    assert set(REQUIRED_AT_MERGE_BASE) - (live - {dropped}) == {dropped}
