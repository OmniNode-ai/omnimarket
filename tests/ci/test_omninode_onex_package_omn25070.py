# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The customer package omninode-onex (OMN-25070, AC2, AC3 and AC5).

omninode-onex is a metadata-only distribution: it carries no code, declares the
one customer launcher ``onex`` with omnibase_core's CLI as
its target (omnibase-core 0.47.85 on declares none), and pins each distribution it installs with ``==``. A customer
runs ``uv tool install omninode-onex``, which links only the named package's
launchers, so exactly ``onex`` lands on PATH; ``omni-agent`` is not a customer
command (operator ruling, 2026-11-25).

Failure modes each test catches: a launcher missing or an extra one added; a
launcher whose target does not load from the installed omnibase_core, or differs
from the one an earlier core still declares; a range pin
that lets a customer resolve an unreviewed version; a wheel that copies another
distribution's code; built wheel metadata that drifts from pyproject.toml; an omnimarket
pin older than the first release carrying the onex setup fix.

AC5 (amended 2026-11-18): T1 removes no console script marked ``run_by_lane``.
omnibase_infra's ``config/validation/stack_shape.yaml`` lists every omnimarket
console script with a status; a ``run_by_lane`` one is commanded by a compose
carrier, so dropping it from omnimarket's ``[project.scripts]`` breaks a running
stack, and the customer package must not take it over. Failure modes those
tests catch: a run_by_lane script deleted from pyproject.toml; one whose target
was changed; one added to the customer package; the literal fallback list
drifting from the infra stack shape (the fallback is what hosted CI checks,
where no omnibase_infra checkout exists). Their negative tests run the same
checkers against a scratch copy of a pyproject.toml, so each is shown to fail
without touching the real file.
"""

from __future__ import annotations

import importlib.metadata
import json
import os
import shutil
import subprocess
import tomllib
import zipfile
from pathlib import Path

import pytest
import yaml
from packaging.requirements import Requirement
from packaging.version import Version

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_DIR = REPO_ROOT / "packages" / "omninode-onex"
PYPROJECT = PACKAGE_DIR / "pyproject.toml"
CUSTOMER_LAUNCHERS = {"onex"}
# OMN-25070 amendment 8: onex starts at the omnimarket launcher, which checks the
# sign-in and then runs omnibase_core's cli.
ONEX_LAUNCHER_TARGET = "omnimarket.nodes.node_onex_sign_in_effect.launcher:main"
CORE_CLI_TARGET = "omnibase_core.cli.cli_commands:cli"
# Every first-party distribution a customer install contains, so a later
# release of any of them cannot change what a customer gets.
PINNED_DISTRIBUTIONS = {
    "omnibase-core",
    "omnibase-infra",
    "omnibase-spi",
    "omnimarket",
    "omninode-claude",
    "omninode-memory",
}
FIRST_PARTY_PREFIXES = ("omnibase-", "omninode-")
# OMN-27757: third-party distributions the package caps, never pins, so pip
# resolves the newest onex with no backtrack. Each is a single '<' cap.
CAPPED_DISTRIBUTIONS = {
    "opentelemetry-api",
    "opentelemetry-sdk",
    "opentelemetry-exporter-otlp-proto-http",
}
#: OpenTelemetry contrib 0.(N + offset) pairs with core 1.N (0.66b2 with 1.45.2,
#: 0.67b2 with 1.46.2).
OTEL_CONTRIB_MINOR_OFFSET = 21


def _project() -> dict[str, object]:
    assert PYPROJECT.is_file(), f"{PYPROJECT} is missing"
    with PYPROJECT.open("rb") as stream:
        data = tomllib.load(stream)
    project = data["project"]
    assert isinstance(project, dict)
    return project


def _core_launcher_targets() -> dict[str, str]:
    entry_points = importlib.metadata.distribution("omnibase-core").entry_points
    return {
        ep.name: ep.value
        for ep in entry_points
        if ep.group == "console_scripts" and ep.name in CUSTOMER_LAUNCHERS
    }


@pytest.mark.unit
def test_package_declares_exactly_the_customer_launchers() -> None:
    project = _project()
    assert project["name"] == "omninode-onex"
    scripts = project.get("scripts")
    assert isinstance(scripts, dict)
    assert set(scripts) == CUSTOMER_LAUNCHERS


@pytest.mark.unit
def test_the_launcher_checks_the_sign_in_before_the_installed_omnibase_core_cli() -> (
    None
):
    scripts = _project()["scripts"]
    assert isinstance(scripts, dict)
    for name in CUSTOMER_LAUNCHERS:
        assert scripts[name] == ONEX_LAUNCHER_TARGET, name
        entry = importlib.metadata.EntryPoint(name, scripts[name], "console_scripts")
        assert entry.module.split(".")[0] == "omnimarket", name
        assert callable(entry.load()), name
    assert importlib.metadata.EntryPoint(
        "onex", CORE_CLI_TARGET, "console_scripts"
    ).load()


@pytest.mark.unit
def test_every_dependency_is_pinned_exactly() -> None:
    dependencies = _project()["dependencies"]
    assert isinstance(dependencies, list)
    # Amended 2026-12-07 (OMN-26620, onex 0.0.3): the latest release of every
    # pinned distribution; omninode-claude 0.28.1 carries the --developer-hooks
    # plugin (omniclaude #3374).
    assert "omninode-claude==0.28.1" in dependencies
    # Amended 2026-12-09 (OMN-25070): omnibase-core 0.47.91, the release that frees `onex uninstall`.
    # Amended 2026-12-15 (OMN-26992): omnibase-core 0.47.93, the core omnibase-infra 0.38.105 locks.
    # Amended 2026-12-27 (OMN-25070): omnibase-core 0.47.100 and omnibase-infra 0.38.113,
    # the lowest releases omnimarket allows. Its pyproject.toml says what needs each.
    assert "omnibase-core==0.47.103" in dependencies
    # Amended 2026-12-09 (OMN-25070, onex 0.0.4): the latest omnibase-infra and
    # omninode-memory releases on PyPI, and the 0.0.4 version.
    # Amended 2026-12-10 (OMN-25070, onex 0.0.5): omnibase-infra 0.38.99, the
    # latest on PyPI, and the 0.0.5 version.
    # Amended 2026-12-12 (OMN-27064): omnibase-infra 0.38.102, the first release
    # that vendors the delegation 0009b and inference-response 0000z migrations.
    # Amended 2026-12-15 (OMN-26992): omnibase-infra 0.38.105, the
    # first release that vendors the tenant credentials key slot migration 0011,
    # and omninode-memory 0.18.20, which locks the same core.
    # Amended 2026-12-31 (OMN-28191, onex 0.0.12): omnibase-infra 0.38.117, the first
    # release in which onex delegate says that a cost is not known when it was not
    # measured, with the omnibase-core and omninode-memory releases of the same days.
    assert "omnibase-infra==0.38.117" in dependencies
    assert "omnibase-spi==0.23.16" in dependencies
    assert "omninode-memory==0.18.26" in dependencies
    # Amended 2026-12-15 (OMN-27629 AC10, operator): the next onex release is 0.0.5;
    # the unreleased bump after it merges back in, so PyPI moves 0.0.4 to 0.0.5.
    # Amended 2026-12-17 (OMN-26044): 0.0.6 carries the OpenTelemetry caps, so an
    # unpinned pip or pipx install lands on it and not on the release before.
    # Amended 2026-12-18 (OMN-27629 AC44, operator): 0.0.6 is on PyPI
    # (2026-12-18T03:33:02Z), so the ten providers, the long-lived sign-in and the
    # cloud task type picked automatically ship as 0.0.7.
    # Amended 2026-12-19 (OMN-26044, operator): 0.0.7 is on PyPI pinning omnimarket
    # 0.4.356, which lacks the C14 local routing fix, so that fix ships as 0.0.8.
    # Amended 2026-12-24 (OMN-26620, operator): 0.0.8 is on PyPI (2026-12-19) pinning
    # omnimarket 0.4.357, which still sends a file with secrets to a model, so that fix
    # (OMN-28180) and the first stages of the onex CLI and TUI work ship as 0.0.9.
    # Amended 2026-12-25 (OMN-26620, operator): 0.0.9 is on PyPI (2026-12-24) and its update
    # can take away the onex that works, so the safe update and the rest of the onex CLI
    # and TUI work ship as 0.0.10.
    # Amended 2026-12-27 (OMN-26620, operator): 0.0.10 is on PyPI (2026-12-26) pinning
    # omnimarket 0.4.363, whose check lets some keys in a Claude Code prompt go to a model,
    # so that fix ships as 0.0.11.
    # Amended 2026-12-31 (OMN-28191, operator): 0.0.11 is on PyPI (2026-12-28) pinning
    # omnimarket 0.4.366, whose Claude Code hook does not give a model the files of the open
    # project with their secrets hidden, so that work ships as 0.0.12.
    assert _project()["version"] == "0.0.12"
    requirements = [Requirement(str(item)) for item in dependencies]
    assert {r.name for r in requirements} == PINNED_DISTRIBUTIONS | CAPPED_DISTRIBUTIONS
    for requirement in requirements:
        if requirement.name in CAPPED_DISTRIBUTIONS:
            specifiers = list(requirement.specifier)
            assert len(specifiers) == 1, requirement
            assert specifiers[0].operator == "<", requirement
            assert not requirement.extras, requirement
            assert requirement.marker is None, requirement
            continue
        specifiers = list(requirement.specifier)
        assert len(specifiers) == 1, requirement
        assert specifiers[0].operator == "==", requirement
        assert not requirement.extras, requirement
        assert requirement.marker is None, requirement


@pytest.mark.unit
def test_pins_cover_and_satisfy_omnimarkets_first_party_ranges() -> None:
    # A first-party dependency omnimarket declares but the customer package
    # leaves unpinned floats to whatever is newest on PyPI at install time.
    with (REPO_ROOT / "pyproject.toml").open("rb") as stream:
        declared = tomllib.load(stream)["project"]["dependencies"]
    ranges = {
        r.name: r
        for r in (Requirement(str(item)) for item in declared)
        if r.name.startswith(FIRST_PARTY_PREFIXES)
    }
    dependencies = _project()["dependencies"]
    assert isinstance(dependencies, list)
    pins = {
        r.name: Version(next(iter(r.specifier)).version)
        for r in (Requirement(str(item)) for item in dependencies)
        if r.name not in CAPPED_DISTRIBUTIONS
    }
    unpinned = sorted(set(ranges) - set(pins))
    assert not unpinned, f"first-party dependencies left unpinned: {unpinned}"
    outside = {
        name: (str(pins[name]), str(r.specifier))
        for name, r in ranges.items()
        if not r.specifier.contains(pins[name], prereleases=True)
    }
    assert not outside, f"pins outside omnimarket's declared ranges: {outside}"


@pytest.mark.unit
def test_omnimarket_pin_is_not_newer_than_this_repository() -> None:
    # omninode-onex releases on its own tag, so its omnimarket pin may trail
    # this repository's version; it must never name an unreleased, newer one.
    with (REPO_ROOT / "pyproject.toml").open("rb") as stream:
        own_version = Version(tomllib.load(stream)["project"]["version"])
    dependencies = _project()["dependencies"]
    assert isinstance(dependencies, list)
    pins = {
        Requirement(str(item)).name: Requirement(str(item)) for item in dependencies
    }
    pinned = Version(next(iter(pins["omnimarket"].specifier)).version)
    assert pinned <= own_version, (pinned, own_version)


@pytest.mark.unit
def test_built_wheel_carries_no_code_and_matches_pyproject(tmp_path: Path) -> None:
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not on PATH")
    project = _project()
    built = subprocess.run(
        [uv, "build", "--wheel", "--out-dir", str(tmp_path), str(PACKAGE_DIR)],
        capture_output=True,
        text=True,
        check=False,
        timeout=600,
    )
    assert built.returncode == 0, built.stderr
    wheels = list(tmp_path.glob("omninode_onex-*.whl"))
    assert len(wheels) == 1, wheels
    with zipfile.ZipFile(wheels[0]) as wheel:
        names = wheel.namelist()
        dist_info = f"omninode_onex-{project['version']}.dist-info/"
        assert names
        assert all(name.startswith(dist_info) for name in names), names
        entry_points = wheel.read(dist_info + "entry_points.txt").decode()
        metadata = wheel.read(dist_info + "METADATA").decode()
    declared = {
        line.split("=", 1)[0].strip()
        for line in entry_points.splitlines()
        if "=" in line
    }
    assert declared == CUSTOMER_LAUNCHERS, entry_points
    requires = sorted(
        line.split(":", 1)[1].strip()
        for line in metadata.splitlines()
        if line.startswith("Requires-Dist:")
    )
    dependencies = project["dependencies"]
    assert isinstance(dependencies, list)
    assert requires == sorted(str(item) for item in dependencies)


# omnimarket 0.4.324 is the first release carrying the onex setup fix
# (omnimarket#6486); a customer install pinned below it runs an `onex setup`
# that crashes.
ONEX_SETUP_FIX_RELEASE = Version("0.4.324")


@pytest.mark.unit
def test_omnimarket_pin_carries_the_onex_setup_fix() -> None:
    dependencies = _project()["dependencies"]
    assert isinstance(dependencies, list)
    pins = {
        Requirement(str(item)).name: Requirement(str(item)) for item in dependencies
    }
    pinned = Version(next(iter(pins["omnimarket"].specifier)).version)
    assert pinned >= ONEX_SETUP_FIX_RELEASE, pinned


# omnimarket 0.4.335 carries the store read that survives a killed writer and
# the dashboard start on a new install (OMN-25070, 2026-12-03).
STORE_READ_FIX_RELEASE = Version("0.4.335")


@pytest.mark.unit
def test_omnimarket_pin_carries_the_store_read_fix() -> None:
    dependencies = _project()["dependencies"]
    assert isinstance(dependencies, list)
    pins = {
        Requirement(str(item)).name: Requirement(str(item)) for item in dependencies
    }
    pinned = Version(next(iter(pins["omnimarket"].specifier)).version)
    assert pinned >= STORE_READ_FIX_RELEASE, pinned


@pytest.mark.unit
def test_release_workflow_has_its_own_tag_and_checks_the_installer_pin() -> None:
    import fnmatch

    import yaml

    workflows = REPO_ROOT / ".github" / "workflows"
    onex = yaml.safe_load((workflows / "release-omninode-onex.yml").read_text())
    market = yaml.safe_load((workflows / "release.yml").read_text())
    onex_tags = onex[True]["push"]["tags"]
    market_tags = market[True]["push"]["tags"]
    version = _project()["version"]
    onex_tag = f"omninode-onex-v{version}"
    assert any(fnmatch.fnmatch(onex_tag, p) for p in onex_tags)
    assert not any(fnmatch.fnmatch(onex_tag, p) for p in market_tags)
    assert not any(fnmatch.fnmatch("v0.4.321", p) for p in onex_tags)
    steps = "\n".join(
        str(step.get("run", "")) for step in onex["jobs"]["release"]["steps"]
    )
    assert "packages/omninode-onex/pyproject.toml" in steps
    assert "packages/omninode-onex/installer.json" in steps
    assert "node_onex_installer_render_compute.runtime_onex_installer_render" in steps
    assert "verify_pypi_pin_resolvability.py dist/" in steps


# AC5: the console scripts the infra stack runs stay declared.

MARKET_PYPROJECT = REPO_ROOT / "pyproject.toml"
STACK_SHAPE_RELATIVE = Path("config") / "validation" / "stack_shape.yaml"
RUN_BY_LANE = "run_by_lane"

# Mirrors omnibase_infra dev config/validation/stack_shape.yaml, console_scripts
# -> omnimarket -> omnimarket-projection-api (status: run_by_lane), read
# 2026-11-20. When a sibling checkout exists, test_run_by_lane_scripts_kept
# fails if this drifts.
RUN_BY_LANE_LITERAL: dict[str, str] = {
    "omnimarket-projection-api": "omnimarket.projection.api_server:main",
}


def _find_infra_stack_shape() -> Path | None:
    """Locate a sibling omnibase_infra checkout's stack_shape.yaml, or None."""
    roots: list[Path] = []
    workspace_root = os.environ.get("OMNI_HOME")
    if workspace_root:
        roots.append(Path(workspace_root))
    roots.extend(REPO_ROOT.resolve().parents)
    for root in roots:
        for candidate in (
            root / "omnibase_infra",
            root / "omnibase" / "repos" / "omnibase_infra",
        ):
            path = candidate / STACK_SHAPE_RELATIVE
            if path.is_file():
                return path
    return None


def _derive_run_by_lane(stack_shape: Path) -> dict[str, str]:
    data = yaml.safe_load(stack_shape.read_text(encoding="utf-8"))
    entries = data["console_scripts"]["omnimarket"]
    return {
        name: entry["target"]
        for name, entry in entries.items()
        if entry.get("status") == RUN_BY_LANE
    }


def _expected_run_by_lane() -> dict[str, str]:
    stack_shape = _find_infra_stack_shape()
    if stack_shape is not None:
        return _derive_run_by_lane(stack_shape)
    return dict(RUN_BY_LANE_LITERAL)


def _scripts(pyproject: Path) -> dict[str, str]:
    with pyproject.open("rb") as stream:
        data = tomllib.load(stream)
    scripts = data["project"].get("scripts", {})
    assert isinstance(scripts, dict)
    return scripts


def check_run_by_lane_scripts_kept(pyproject: Path, expected: dict[str, str]) -> None:
    """Raise AssertionError unless every expected script is declared as is."""
    assert expected, "no run_by_lane scripts to check; the source is empty"
    scripts = _scripts(pyproject)
    for name, target in expected.items():
        assert name in scripts, f"run_by_lane script {name} is gone from {pyproject}"
        assert scripts[name] == target, (
            f"run_by_lane script {name} targets {scripts[name]!r}, "
            f"the infra stack runs {target!r}"
        )


def check_customer_package_scripts(pyproject: Path, expected: dict[str, str]) -> None:
    """Raise AssertionError unless the customer package declares only its two."""
    scripts = _scripts(pyproject)
    assert set(scripts) == CUSTOMER_LAUNCHERS, sorted(scripts)
    assert not set(scripts) & set(expected), sorted(scripts)


@pytest.mark.unit
def test_run_by_lane_scripts_kept() -> None:
    # Runs everywhere, never skips: hosted CI has no omnibase_infra checkout and
    # checks the literal list; where a sibling checkout exists, the literal list
    # must also still mirror the infra stack shape.
    stack_shape = _find_infra_stack_shape()
    if stack_shape is not None:
        assert _derive_run_by_lane(stack_shape) == RUN_BY_LANE_LITERAL, (
            f"update RUN_BY_LANE_LITERAL to mirror {stack_shape}"
        )
    check_run_by_lane_scripts_kept(MARKET_PYPROJECT, RUN_BY_LANE_LITERAL)


@pytest.mark.unit
def test_customer_package_does_not_declare_run_by_lane_scripts() -> None:
    check_customer_package_scripts(PYPROJECT, _expected_run_by_lane())


def _scratch_pyproject(tmp_path: Path, source: Path, old: str, new: str) -> Path:
    text = source.read_text(encoding="utf-8")
    assert old in text, f"scratch edit target {old!r} not found"
    scratch = tmp_path / "pyproject.toml"
    scratch.write_text(text.replace(old, new, 1), encoding="utf-8")
    return scratch


@pytest.mark.unit
def test_removed_run_by_lane_script_is_caught(tmp_path: Path) -> None:
    name, target = next(iter(RUN_BY_LANE_LITERAL.items()))
    scratch = _scratch_pyproject(
        tmp_path, MARKET_PYPROJECT, f'{name} = "{target}"\n', ""
    )
    with pytest.raises(AssertionError, match="is gone"):
        check_run_by_lane_scripts_kept(scratch, RUN_BY_LANE_LITERAL)


@pytest.mark.unit
def test_retargeted_run_by_lane_script_is_caught(tmp_path: Path) -> None:
    name, target = next(iter(RUN_BY_LANE_LITERAL.items()))
    scratch = _scratch_pyproject(
        tmp_path, MARKET_PYPROJECT, f'{name} = "{target}"', f'{name} = "{target}_moved"'
    )
    with pytest.raises(AssertionError, match="targets"):
        check_run_by_lane_scripts_kept(scratch, RUN_BY_LANE_LITERAL)


@pytest.mark.unit
def test_run_by_lane_script_in_customer_package_is_caught(tmp_path: Path) -> None:
    name, target = next(iter(RUN_BY_LANE_LITERAL.items()))
    old = f'onex = "{ONEX_LAUNCHER_TARGET}"\n'
    scratch = _scratch_pyproject(
        tmp_path, PYPROJECT, old, old + f'{name} = "{target}"\n'
    )
    with pytest.raises(AssertionError):
        check_customer_package_scripts(scratch, RUN_BY_LANE_LITERAL)


@pytest.mark.unit
def test_a_leaked_omni_agent_launcher_is_caught(tmp_path: Path) -> None:
    # Negative control (OMN-25070 ruling 2026-11-25): the customer install
    # exposes only onex, so a re-added omni-agent must fail the launcher check.
    old = f'onex = "{ONEX_LAUNCHER_TARGET}"\n'
    scratch = _scratch_pyproject(
        tmp_path,
        PYPROJECT,
        old,
        old + 'omni-agent = "omnibase_core.cli.cli_commands:cli"\n',
    )
    with pytest.raises(AssertionError):
        check_customer_package_scripts(scratch, RUN_BY_LANE_LITERAL)


# Amended 2026-12-07 (OMN-26620, onex 0.0.3): omnimarket 0.4.340 is the first
# release that carries omnimarket#7450, the onex 0.0.3 work (the merge commit
# 5b44032bb3228b0e09e91ed62bf3966ffe5fdad8 is an ancestor of tag v0.4.340;
# v0.4.339 diverges from it). An onex 0.0.3 that pins an older omnimarket
# installs the 0.0.2 code under the 0.0.3 name.
ONEX_003_CODE_RELEASE = Version("0.4.340")


@pytest.mark.unit
def test_the_omnimarket_pin_carries_the_onex_003_code() -> None:
    pins = {Requirement(r).name: Requirement(r) for r in _project()["dependencies"]}
    spec = list(pins["omnimarket"].specifier)
    assert len(spec) == 1, spec
    assert spec[0].operator == "==", spec
    assert Version(spec[0].version) >= ONEX_003_CODE_RELEASE, spec[0].version


# Amended 2026-12-09 (OMN-25070, onex 0.0.4): omnimarket 0.4.344 is the release
# cut after omnimarket#7504 (the onex stack) and omnimarket#7536 (this installer,
# update and uninstall work) merge; dev declares 0.4.344 and PyPI's latest is
# 0.4.343, which carries neither. An onex 0.0.4 that pins an older omnimarket
# installs the 0.0.3 code under the 0.0.4 name.
ONEX_004_CODE_RELEASE = Version("0.4.344")


@pytest.mark.unit
def test_the_omnimarket_pin_carries_the_onex_004_code() -> None:
    pins = {Requirement(r).name: Requirement(r) for r in _project()["dependencies"]}
    spec = list(pins["omnimarket"].specifier)
    assert len(spec) == 1, spec
    assert spec[0].operator == "==", spec
    assert Version(spec[0].version) >= ONEX_004_CODE_RELEASE, spec[0].version


# Amended 2026-12-10 (OMN-25070, onex 0.0.5): omnimarket 0.4.345 is the first
# release carrying omnimarket#7588 (uninstall and installer review notes);
# 0.4.344 does not. An onex
# 0.0.5 that pins an older omnimarket installs the 0.0.4 code under the 0.0.5 name.
ONEX_005_CODE_RELEASE = Version("0.4.345")


@pytest.mark.unit
def test_the_omnimarket_pin_carries_the_onex_005_code() -> None:
    pins = {Requirement(r).name: Requirement(r) for r in _project()["dependencies"]}
    spec = list(pins["omnimarket"].specifier)
    assert len(spec) == 1, spec
    assert spec[0].operator == "==", spec
    assert Version(spec[0].version) >= ONEX_005_CODE_RELEASE, spec[0].version


# Amended 2026-12-12 (OMN-27282, onex 0.0.5): the sign-in setting that lets local
# commands run with no person session lives in the sign-in node contract. It was
# added by omnimarket#7617 (merged 2026-12-12); 0.4.348 is the first release tag
# carrying it. A customer install pinned to an older omnimarket still refuses every
# command until a person signs in. The release is a constant, as for the codes
# above, because a hosted checkout holds no release tags to derive it from.
SIGN_IN_CONTRACT = (
    REPO_ROOT
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_onex_sign_in_effect"
    / "contract.yaml"
)
SIGN_IN_SETTING_RELEASE = Version("0.4.348")


@pytest.mark.unit
def test_the_omnimarket_pin_carries_the_sign_in_setting() -> None:
    contract = yaml.safe_load(SIGN_IN_CONTRACT.read_text(encoding="utf-8"))
    sign_in = contract["config"]["sign_in"]
    setting = next(key for key in sign_in if key.startswith("require_cloud_sign_in"))

    pins = {Requirement(r).name: Requirement(r) for r in _project()["dependencies"]}
    spec = list(pins["omnimarket"].specifier)
    assert len(spec) == 1, spec
    assert spec[0].operator == "==", spec
    assert Version(spec[0].version) >= SIGN_IN_SETTING_RELEASE, (
        f"omnimarket=={spec[0].version} predates {setting}, first released in "
        f"{SIGN_IN_SETTING_RELEASE}"
    )


# Amended 2026-12-17 (OMN-26044, onex 0.0.5): omnimarket#8041 makes a prompt that
# states no task (one or two words, one short plain question) a conversational
# shape that is sent no acceptance-rules block, so the customer's `onex delegate`
# answers "What is 2+2?" and "go ahead" instead of refusing them. 0.4.354 is the
# first release carrying it; 0.4.353 does not. The release is a constant, as for
# the codes above, because a hosted checkout holds no release tags to derive it
# from.
SHORT_QUESTION_DELEGATION_FIX_RELEASE = Version("0.4.354")


@pytest.mark.unit
def test_the_omnimarket_pin_carries_the_short_question_delegation_fix() -> None:
    pins = {Requirement(r).name: Requirement(r) for r in _project()["dependencies"]}
    spec = list(pins["omnimarket"].specifier)
    assert len(spec) == 1, spec
    assert spec[0].operator == "==", spec
    assert Version(spec[0].version) >= SHORT_QUESTION_DELEGATION_FIX_RELEASE, (
        f"omnimarket=={spec[0].version} predates the short-question delegation "
        f"fix, first released in {SHORT_QUESTION_DELEGATION_FIX_RELEASE}"
    )


# OMN-27757 / OMN-26044: omnibase-infra admits OpenTelemetry core <2.0 but its
# instrumentation only below a contrib cap, and contrib 0.(N + 21) pairs with
# core 1.N. Left unpaired, pip takes the newest core, finds no admitted
# instrumentation for it, backtracks, and steps omninode-onex down one release:
# `pipx install omninode-onex` installed 0.0.4 (sign-in gate on) while 0.0.5 was
# newest, and the C13 and C14 customer probes read "Sign in first".


def _cap(requirement: Requirement) -> Version:
    caps = [Version(s.version) for s in requirement.specifier if s.operator == "<"]
    assert len(caps) == 1, f"{requirement} must carry exactly one '<' cap"
    return caps[0]


def _installed_infra_instrumentation_cap() -> Version:
    requires = importlib.metadata.requires("omnibase-infra") or []
    caps = {
        r.name: _cap(r)
        for r in (Requirement(item) for item in requires)
        if r.marker is None and r.name.startswith("opentelemetry-instrumentation")
    }
    assert caps, "omnibase-infra declares no opentelemetry-instrumentation dependency"
    assert len(set(caps.values())) == 1, f"instrumentation caps differ: {caps}"
    return next(iter(caps.values()))


def _core_caps() -> dict[str, Version]:
    dependencies = _project()["dependencies"]
    assert isinstance(dependencies, list)
    return {
        r.name: _cap(r)
        for r in (Requirement(str(item)) for item in dependencies)
        if r.name in CAPPED_DISTRIBUTIONS
    }


def _unpaired_core_caps(
    core_caps: dict[str, Version], contrib_cap: Version
) -> dict[str, str]:
    expected = Version(f"1.{contrib_cap.minor - OTEL_CONTRIB_MINOR_OFFSET}")
    return {
        name: f"<{cap}, pairs with <{expected}"
        for name, cap in core_caps.items()
        if cap != expected
    }


@pytest.mark.unit
def test_opentelemetry_core_caps_pair_with_infras_instrumentation_cap() -> None:
    core_caps = _core_caps()
    assert set(core_caps) == CAPPED_DISTRIBUTIONS, core_caps
    unpaired = _unpaired_core_caps(core_caps, _installed_infra_instrumentation_cap())
    assert not unpaired, (
        "OpenTelemetry core caps do not pair with omnibase-infra's instrumentation "
        f"cap, so pip backtracks omninode-onex to an older release: {unpaired}"
    )


@pytest.mark.unit
def test_the_pairing_check_catches_an_unpaired_cap() -> None:
    contrib = Version("0.67")
    paired = dict.fromkeys(CAPPED_DISTRIBUTIONS, Version("1.46.0"))
    assert _unpaired_core_caps(paired, contrib) == {}
    assert _unpaired_core_caps({"opentelemetry-api": Version("2.0.0")}, contrib)
    assert _unpaired_core_caps({"opentelemetry-sdk": Version("1.47.0")}, contrib)


@pytest.mark.integration
@pytest.mark.slow
def test_unpinned_pip_resolves_this_release(tmp_path: Path) -> None:
    """pip, unpinned, beside the public index, picks the release this package declares.

    pip runs on Python 3.12 for the host it runs on. Fails at the merge base:
    with no OpenTelemetry caps pip backtracks the 0.0.5 metadata and resolves
    0.0.4 from the index.

    When the package pins the omnimarket release this checkout becomes, that
    release is on PyPI only after the merge, so its wheel is built here as well.
    """
    uv = shutil.which("uv")
    assert uv is not None, "uv is not on PATH"
    pins = {Requirement(r).name: Requirement(r) for r in _project()["dependencies"]}
    with MARKET_PYPROJECT.open("rb") as stream:
        market = tomllib.load(stream)["project"]["version"]
    sources = [PACKAGE_DIR]
    if pins["omnimarket"].specifier.contains(market, prereleases=True):
        sources.append(REPO_ROOT)
    for source in sources:
        built = subprocess.run(
            [uv, "build", "--wheel", "--out-dir", str(tmp_path / "dist"), str(source)],
            capture_output=True,
            text=True,
            check=False,
            timeout=600,
        )
        assert built.returncode == 0, built.stderr
    report = tmp_path / "report.json"
    resolved = subprocess.run(
        [
            uv,
            "tool",
            "run",
            "--python",
            "3.12",
            "--from",
            "pip",
            "pip",
            "install",
            "--dry-run",
            "--ignore-installed",
            "--quiet",
            "--report",
            str(report),
            "--find-links",
            str(tmp_path / "dist"),
            "omninode-onex",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=1200,
        env={**os.environ, "PIP_CONFIG_FILE": os.devnull},
    )
    assert resolved.returncode == 0, resolved.stderr[-4000:]
    installs = json.loads(report.read_text(encoding="utf-8"))["install"]
    versions = {
        item["metadata"]["name"]: item["metadata"]["version"] for item in installs
    }
    assert versions.get("omninode-onex") == _project()["version"], versions


# Added 2026-12-18 (OMN-27629, onex 0.0.7): omnimarket#8163 carries the onex 0.0.7 code (the
# ten-provider list, the long-lived sign-in offered in the onex TUI and the cloud task type picked
# from the prompt). It merged after 0.4.355 was cut, so 0.4.356 is the first release carrying it and
# a 0.0.7 package pinned to an older omnimarket would install the 0.0.6 code under the 0.0.7 name.
# The release is a constant, as for the fixes above, because a hosted checkout holds no release
# tags to derive it from.
ONEX_007_CODE_RELEASE = Version("0.4.356")


@pytest.mark.unit
def test_the_omnimarket_pin_carries_the_onex_007_code() -> None:
    pins = {Requirement(r).name: Requirement(r) for r in _project()["dependencies"]}
    spec = list(pins["omnimarket"].specifier)
    assert len(spec) == 1, spec
    assert spec[0].operator == "==", spec
    assert Version(spec[0].version) >= ONEX_007_CODE_RELEASE, (
        f"omnimarket=={spec[0].version} predates the onex 0.0.7 code, "
        f"first released in {ONEX_007_CODE_RELEASE}"
    )


# Added 2026-12-24 (OMN-26620, onex 0.0.9): omnimarket#8535 (a secret file is never sent to a
# model), #8526, #8699 and #8704 (the first stages of the onex CLI and TUI work) and #8808 (only
# their owner can read the event files) are first released together in 0.4.361. onex 0.0.8 pins
# 0.4.357, which has none of them. A constant, as for the fixes around it.
ONEX_009_CODE_RELEASE = Version("0.4.361")


@pytest.mark.unit
def test_the_omnimarket_pin_carries_the_onex_009_code() -> None:
    pins = {Requirement(r).name: Requirement(r) for r in _project()["dependencies"]}
    spec = list(pins["omnimarket"].specifier)
    assert len(spec) == 1, spec
    assert spec[0].operator == "==", spec
    assert Version(spec[0].version) >= ONEX_009_CODE_RELEASE, (
        f"omnimarket=={spec[0].version} predates the onex 0.0.9 code, "
        f"first released in {ONEX_009_CODE_RELEASE}"
    )


# Added 2026-12-25 (OMN-26620, onex 0.0.10): omnimarket#8922 (an update that never takes away the
# onex that works) and the change that brings this line (the exact list of parts, the window of
# /update and the installer's menu) are first released together in 0.4.363. onex 0.0.9 pins
# 0.4.361, which has neither. A constant, as for the fixes around it.
ONEX_010_CODE_RELEASE = Version("0.4.363")


@pytest.mark.unit
def test_the_omnimarket_pin_carries_the_onex_010_code() -> None:
    pins = {Requirement(r).name: Requirement(r) for r in _project()["dependencies"]}
    spec = list(pins["omnimarket"].specifier)
    assert len(spec) == 1, spec
    assert spec[0].operator == "==", spec
    assert Version(spec[0].version) >= ONEX_010_CODE_RELEASE, (
        f"omnimarket=={spec[0].version} predates the onex 0.0.10 code, "
        f"first released in {ONEX_010_CODE_RELEASE}"
    )


# Added 2026-12-27 (OMN-26620, onex 0.0.11): omnimarket#9285 keeps a key given to a name, and
# keys of Groq, xAI, Perplexity, GitLab, npm and Stripe, with Claude. It is on PyPI since
# 0.4.365; 0.4.366 is the first release that also carries the notes of onex 0.0.11, which
# /update and the website show. onex 0.0.10 pins 0.4.363, which has neither.
ONEX_011_CODE_RELEASE = Version("0.4.366")


@pytest.mark.unit
def test_the_omnimarket_pin_carries_the_onex_011_code() -> None:
    pins = {Requirement(r).name: Requirement(r) for r in _project()["dependencies"]}
    spec = list(pins["omnimarket"].specifier)
    assert len(spec) == 1, spec
    assert spec[0].operator == "==", spec
    assert Version(spec[0].version) >= ONEX_011_CODE_RELEASE, (
        f"omnimarket=={spec[0].version} predates the onex 0.0.11 code, "
        f"first released in {ONEX_011_CODE_RELEASE}"
    )


# Added 2026-12-30 (OMN-28191): omnimarket#9545 (the Claude Code hook gives a model the files of
# the open project, with the keys and passwords onex recognises hidden) is first released in
# 0.4.368. 0.4.366 and 0.4.367 do not have it.
ONEX_PROJECT_FOLDER_RELEASE = Version("0.4.368")


@pytest.mark.unit
def test_the_omnimarket_pin_carries_the_project_folder_code() -> None:
    pins = {Requirement(r).name: Requirement(r) for r in _project()["dependencies"]}
    spec = list(pins["omnimarket"].specifier)
    assert len(spec) == 1, spec
    assert spec[0].operator == "==", spec
    assert Version(spec[0].version) >= ONEX_PROJECT_FOLDER_RELEASE, (
        f"omnimarket=={spec[0].version} predates the project folder code, "
        f"first released in {ONEX_PROJECT_FOLDER_RELEASE}"
    )


# Added 2026-12-31 (OMN-28191, onex 0.0.12): the Claude Code hook gives a model the files of the
# open project with their secrets hidden, whole since 0.4.369; 0.4.370 is the first release that
# also carries the notes of onex 0.0.12, which /update and the website show.
ONEX_012_CODE_RELEASE = Version("0.4.370")


@pytest.mark.unit
def test_the_omnimarket_pin_carries_the_onex_012_code() -> None:
    pins = {Requirement(r).name: Requirement(r) for r in _project()["dependencies"]}
    spec = list(pins["omnimarket"].specifier)
    assert len(spec) == 1, spec
    assert spec[0].operator == "==", spec
    assert Version(spec[0].version) >= ONEX_012_CODE_RELEASE, (
        f"omnimarket=={spec[0].version} predates the onex 0.0.12 code, "
        f"first released in {ONEX_012_CODE_RELEASE}"
    )


# Added 2026-12-19 (OMN-26044, onex 0.0.8): omnimarket#8209 (the C14 local routing fix, a delegated
# call counts its inference POSTs and names its file tool calls) is first released in 0.4.357, and
# onex 0.0.7 pins 0.4.356, so a customer install of 0.0.7 lacks it. The release is a constant, as
# for the fixes above, because a hosted checkout holds no release tags to derive it from.
ONEX_008_LOCAL_ROUTING_RELEASE = Version("0.4.357")


@pytest.mark.unit
def test_the_omnimarket_pin_carries_the_onex_008_local_routing_fix() -> None:
    pins = {Requirement(r).name: Requirement(r) for r in _project()["dependencies"]}
    spec = list(pins["omnimarket"].specifier)
    assert len(spec) == 1, spec
    assert spec[0].operator == "==", spec
    assert Version(spec[0].version) >= ONEX_008_LOCAL_ROUTING_RELEASE, (
        f"omnimarket=={spec[0].version} predates the onex 0.0.8 local routing fix, "
        f"first released in {ONEX_008_LOCAL_ROUTING_RELEASE}"
    )
