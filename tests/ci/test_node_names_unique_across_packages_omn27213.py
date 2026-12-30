# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""No two installed distributions may claim one ``onex.nodes`` or ``onex.cli`` name (OMN-27213).

On a clean onex 0.0.4 install omnibase_infra and omnimarket both registered
``node_baseline_capture``, so running it by name was refused
("Two installed packages both provide a node called node_baseline_capture") and
each repository's own node check passed: each read only its own package. The
clash was first seen at the release-candidate check; Jonah asked for the
comparison to run against every package onex installs, at each repository's
pinned versions, in that repository's CI.

What this test reads, and why it is the closure:

* The test environment. ``uv sync`` installs this repository's ``uv.lock`` set
  -- the same lock the CI test job syncs -- and the onex closure pins
  (``packages/omninode-onex/pyproject.toml`` in this repository, or the
  published onex 0.0.5 pins) hold the same core/infra/spi/memory versions the
  lock resolves. ``importlib.metadata`` over ``sys.path`` is therefore the
  installed closure: every distribution a customer's ``onex`` install resolves
  from the same pins, with exactly the entry points the resolver sees.
* The two entry-point groups: ``onex.nodes`` (``onex node <name>``) and
  ``onex.cli`` (the command surface). One name in either group claimed by two
  distributions is a shadow resolved in iteration order, not an override --
  the hazard the ``onex.cli`` block in this repository's ``pyproject.toml``
  already documents ("two distributions claiming one name resolve in
  iteration order (a shadow, not an override)").

The real-environment test is expected RED until the omnimarket
``node_baseline_capture`` -> ``node_baseline_probe_capture`` rename lands on
dev: today the installed set really does carry both declarations, and this
test is the alarm that refuses to go quiet about it. AC3 (green on dev against
the onex 0.0.5 pins) waits for that rename; AC1's falsifier is the controls
below, which fail closed on a duplicate declaration fixture and pass on one
with no clash.

Falsifier: ``uv run --frozen pytest tests/ci/test_node_names_unique_across_packages_omn27213.py
-q --no-cov -n 0 -p no:randomly`` (OMN-27213 AC1/AC2).
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from tomllib import loads

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
ONEX_MANIFEST = REPO_ROOT / "packages" / "omninode-onex" / "pyproject.toml"

#: The groups the check compares. ``onex.nodes`` is the ``onex node <name>``
#: surface; ``onex.cli`` is the command surface. Both are discovered over
#: installed distributions, so a duplicate name is a cross-package hazard.
ONEX_NAME_GROUPS = ("onex.nodes", "onex.cli")

_RE_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+)$")
_FIRST_PARTY_PREFIXES = ("omnibase-", "omninode-", "omnimarket")


@dataclass(frozen=True)
class DeclaredEntryPoint:
    """One entry-point declaration: its group, name, target, and distribution."""

    group: str
    name: str
    value: str
    distribution: str


def normalized_name(name: str) -> str:
    """PEP 503 normalization, so ``OmniMarket`` and ``omnimarket`` are one name."""
    return re.sub(r"[-_.]+", "-", name).lower()


def scan_duplicate_names(declared: list[DeclaredEntryPoint]) -> list[str]:
    """Every entry-point name claimed by two distributions, one refusal line each.

    Each refusal names the name and both distributions.
    """
    claims: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for entry in declared:
        claims[entry.name][entry.distribution].append(entry.value)
    refusals: list[str] = []
    for name in sorted(claims):
        by_distribution = claims[name]
        if len(by_distribution) < 2:
            continue
        distributions = sorted(by_distribution)
        refusals.append(
            f"entry-point name {name!r} is declared by "
            f"{len(distributions)} distributions: "
            + "; ".join(
                f"{distribution} ({', '.join(sorted(by_distribution[distribution]))})"
                for distribution in distributions
            )
            + ". Two distributions claiming one name resolve in iteration order"
            " (a shadow, not an override)."
        )
    return refusals


def installed_declarations(group: str) -> list[DeclaredEntryPoint]:
    """Every declaration of ``group`` over the installed environment."""
    return [
        DeclaredEntryPoint(
            group=group,
            name=entry.name,
            value=entry.value,
            distribution=(
                normalized_name(entry.dist.name)
                if entry.dist is not None
                else "<unknown>"
            ),
        )
        for entry in metadata.entry_points(group=group)
    ]


def installed_distribution_names() -> set[str]:
    """The normalized names of every distribution installed in this environment."""
    return {
        normalized_name(distribution.metadata["Name"] or "")
        for distribution in metadata.distributions()
    }


def read_onex_pins() -> dict[str, str]:
    """The closure pins, from this repository's onex manifest when it ships one."""
    if not ONEX_MANIFEST.exists():
        return {}
    manifest = loads(ONEX_MANIFEST.read_text(encoding="utf-8"))
    pins: dict[str, str] = {}
    for requirement in manifest.get("project", {}).get("dependencies", []):
        match = _RE_PIN.match(requirement.strip())
        if match is not None:
            pins[normalized_name(match.group(1))] = match.group(2)
    return pins


@pytest.mark.parametrize("group", ONEX_NAME_GROUPS)
def test_node_names_unique_across_packages(group: str) -> None:
    """One distribution per name in ``group`` across the installed closure (OMN-27213 AC1/AC3).

    Expected RED on dev today: omnimarket and omnibase_infra both still declare
    ``node_baseline_capture`` (the rename to ``node_baseline_probe_capture``
    lands separately); this is the alarm the ticket asks for, and it names the
    offending name and both distributions when it fires.
    """
    refusals = scan_duplicate_names(installed_declarations(group))
    divergence = manifest_lock_divergence()
    assert not refusals, (
        f"Two installed distributions declare the same entry-point name in the "
        f"installed onex closure ({group}). Each refusal names the name and both "
        f"distributions:\n"
        + "\n".join(refusals)
        + (
            "\nThe onex manifest pins also lag the installed closure (release "
            "refresh owes this): " + "; ".join(divergence)
            if divergence
            else ""
        )
    )


def test_control_duplicate_node_name_declaration_is_refused_naming_both_distributions() -> (
    None
):
    """AC1 falsifier: a second ``node_baseline_capture`` declaration fails the scan, naming the name and both distributions."""
    declarations = [
        DeclaredEntryPoint(
            group="onex.nodes",
            name="node_baseline_capture",
            value="omnibase_infra.nodes.node_baseline_capture",
            distribution="omnibase-infra",
        ),
        DeclaredEntryPoint(
            group="onex.nodes",
            name="node_baseline_capture",
            value="omnimarket.nodes.node_baseline_capture",
            distribution="omnimarket",
        ),
    ]
    refusals = scan_duplicate_names(declarations)
    assert len(refusals) == 1, refusals
    refusal = refusals[0]
    assert "node_baseline_capture" in refusal
    assert "omnibase-infra" in refusal
    assert "omnimarket" in refusal


def test_control_unique_declarations_pass_the_scan() -> None:
    """AC1 falsifier's green side: the same scan passes on declarations with no clash."""
    declarations = [
        DeclaredEntryPoint(
            group="onex.nodes",
            name="node_baseline_probe_capture",
            value="omnimarket.nodes.node_baseline_probe_capture",
            distribution="omnimarket",
        ),
        DeclaredEntryPoint(
            group="onex.nodes",
            name="node_baseline_capture",
            value="omnibase_infra.nodes.node_baseline_capture",
            distribution="omnibase-infra",
        ),
    ]
    assert scan_duplicate_names(declarations) == []


def test_control_duplicate_declaration_mirrors_a_real_declaration_in_this_repository() -> (
    None
):
    """The control's second declaration mirrors a real declaration in this repository's pyproject.toml.

    If omnimarket renamed ``node_baseline_capture`` to
    ``node_baseline_probe_capture``, this control fails and must be updated to
    mirror the post-rename declaration; a control that mirrors nothing guards
    nothing.
    """
    manifest = loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    entry_points = manifest.get("project", {}).get("entry-points", {})
    for group in ONEX_NAME_GROUPS:
        declared = entry_points.get(group, {})
        if (
            "node_baseline_capture" in declared
            or "node_baseline_probe_capture" in declared
        ):
            return
    pytest.fail(
        "no node_baseline_capture (or post-rename node_baseline_probe_capture) "
        "declaration found in this repository's pyproject.toml; the control's "
        "second declaration must mirror a real one"
    )


def test_installed_closure_holds_the_onex_closure_distributions() -> None:
    """The environment the scan reads is the closure: the manifest's node-bearing pins are installed.

    This is what makes the real-environment test a check of the pinned closure
    rather than of whatever happens to sit on ``sys.path``. The manifest pins
    every distribution it installs with ``==``, but ``omninode-claude`` is the
    Claude Code plugin the ``onex delegation on`` install adds; it ships no
    ``onex.nodes`` or ``onex.cli`` entry points and is not in this repository's
    dev sync set, so the closure check covers the node-bearing pins.

    Presence is required; version equality is not, because the manifest is
    refreshed at release and can lag the repository's own lock (on dev the
    manifest still pins omnimarket==0.4.345 while the lock carries 0.4.348).
    Any such divergence is named in the scan's own failure text when the scan
    fails, so the scan's RED is not mistaken for a bare name clash when the
    pins have also moved.
    """
    pins = read_onex_pins()
    if not pins:
        pytest.skip("this repository ships no packages/omninode-onex manifest")
    installed = installed_distribution_names()
    node_bearing = {
        name: version for name, version in pins.items() if name != "omninode-claude"
    }
    missing = sorted(name for name in node_bearing if name not in installed)
    assert not missing, (
        f"the onex closure pins {missing} but they are not installed; the scan "
        "would not be checking the pinned closure. Run uv sync."
    )


def manifest_lock_divergence() -> list[str]:
    """The node-bearing pins whose installed version differs from the manifest pin."""
    installed = installed_distribution_names()
    return [
        f"{name}: manifest pins {version}, installed {metadata.version(name)}"
        for name, version in sorted(read_onex_pins().items())
        if name != "omninode-claude"
        and name in installed
        and metadata.version(name) != version
    ]


def test_onex_manifest_pins_the_closure_exactly() -> None:
    """The closure the scan checks is pinned with ``==``, per the onex manifest's own comment."""
    pins = read_onex_pins()
    if not pins:
        pytest.skip("this repository ships no packages/omninode-onex manifest")
    manifest = loads(ONEX_MANIFEST.read_text(encoding="utf-8"))
    # Amended 2026-12-17 (OMN-26044): the manifest also caps third-party
    # OpenTelemetry core so pip resolves the newest onex; those caps hold no
    # entry points and are not part of the first-party closure pinned here.
    requirements = [
        requirement
        for requirement in manifest.get("project", {}).get("dependencies", [])
        if requirement.strip().startswith(_FIRST_PARTY_PREFIXES)
    ]
    unpinned = [
        requirement
        for requirement in requirements
        if _RE_PIN.match(requirement.strip()) is None
    ]
    assert not unpinned, (
        f"the onex manifest pins every distribution with ==; these are not: {unpinned}"
    )
    assert len(pins) == len(requirements)
