# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-20001 - CI reads sibling repositories only at the version this repo pins.

A workflow that clones, checks out or calls a sibling at its live branch turns
this repository red when the sibling merges. Every sibling read here resolves
to a lock version, a release tag or a sha. The Event Registry Drift job is
owned by the sibling-pin-drift-check lane and is not scanned.
A workflow_call-only reusable hosted for other repos pins omnibase_infra by
full commit sha instead of the lock tag, because it runs in its caller's CI.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
SIBLINGS = (
    "omnibase_core",
    "omnibase_spi",
    "omnibase_infra",
    "omnimemory",
    "omniclaude",
    "omniintelligence",
    "onex_change_control",
)
OWNED_ELSEWHERE_JOBS = {("ci.yml", "event-registry-drift")}
LOCK_PACKAGE = {
    "omnibase_core": "omnibase-core",
    "omnibase_spi": "omnibase-spi",
    "omnibase_infra": "omnibase-infra",
    "omnimemory": "omninode-memory",
}
MOVING_REFS = {"", "main", "dev", "master", "HEAD"}

_CLONE = re.compile(
    r"git clone\b[^\n]*github\.com/OmniNode-ai/(?P<repo>[a-z_]+)\.git[^\n]*"
)
_USES = re.compile(r"^OmniNode-ai/(?P<repo>[a-z_]+)/[^@]+@(?P<ref>\S+)$")
_LOCK_EXPR = re.compile(r"""\$\(awk -v p=(?P<pkg>[a-z-]+) '[^'\n]*' uv\.lock\)""")


def _hosted_reusables() -> set[str]:
    found = set()
    for path in sorted(WORKFLOWS.glob("*.yml")):
        doc = yaml.safe_load(path.read_text()) or {}
        triggers = doc.get(True, doc.get("on"))
        if isinstance(triggers, dict) and set(triggers) == {"workflow_call"}:
            found.add(path.name)
    return found


def _steps() -> list[tuple[str, str, dict[str, Any]]]:
    found = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        doc = yaml.safe_load(path.read_text()) or {}
        for job_id, job in (doc.get("jobs") or {}).items():
            if (path.name, job_id) in OWNED_ELSEWHERE_JOBS or not isinstance(job, dict):
                continue
            if "uses" in job:
                found.append((path.name, job_id, {"uses": job["uses"]}))
            for step in job.get("steps") or []:
                found.append((path.name, job_id, step))
    return found


def _lock_version(package: str) -> str:
    lock = (REPO_ROOT / "uv.lock").read_text()
    match = re.search(
        rf'^name = "{re.escape(package)}"\nversion = "([^"]+)"', lock, re.M
    )
    assert match, f"{package} has no uv.lock entry"
    return match.group(1)


def _lock_pin(package: str, lock: str | None = None) -> tuple[str, str, str]:
    """(version, ref, dev tag) the pins step resolves from this repo's uv.lock.

    A registry source is checked out at ``v<version>``; a git source locked to
    one commit is checked out at that commit, and its ``?tag=dev-...`` (if any)
    is the dev tag.
    """
    if lock is None:
        lock = (REPO_ROOT / "uv.lock").read_text()
    match = re.search(
        rf'^name = "{re.escape(package)}"\nversion = "([^"]+)"', lock, re.M
    )
    assert match, f"{package} has no uv.lock entry"
    version = match.group(1)
    git = re.search(
        rf'^name = "{re.escape(package)}"\nversion = "[^"]+"\n'
        r'source = \{ git = "[^"#?]+(?:\?tag=(?P<tag>dev-[^"#]+))?#(?P<sha>[0-9a-f]{40})" \}',
        lock,
        re.M,
    )
    if git:
        return version, git["sha"], git["tag"] or ""
    return version, f"v{version}", ""


def sibling_reads(
    steps: list[tuple[str, str, dict[str, Any]]],
) -> list[tuple[str, str, str, str]]:
    """(workflow, job, repo, unpinned-reason or '') for every sibling read."""
    reads = []
    for wf, job, step in steps:
        uses = str(step.get("uses", ""))
        m = _USES.match(uses)
        if m and m["repo"] in SIBLINGS:
            bad = "moving ref" if m["ref"] in MOVING_REFS else ""
            reads.append((wf, job, m["repo"], bad))
        with_ = step.get("with") or {}
        repo = str(with_.get("repository", "")).removeprefix("OmniNode-ai/")
        if repo in SIBLINGS:
            ref = str(with_.get("ref", ""))
            reads.append((wf, job, repo, "moving ref" if ref in MOVING_REFS else ""))
        for line in str(step.get("run", "")).splitlines():
            c = _CLONE.search(line)
            if c and c["repo"] in SIBLINGS:
                pinned = "--branch " in line and not re.search(
                    r"--branch\s+(dev|main)\b", line
                )
                pinned = pinned or "checkout --detach" in line
                reads.append((wf, job, c["repo"], "" if pinned else "no pinned ref"))
    return reads


def test_scan_sees_sibling_reads() -> None:
    """Positive control: the scan finds the known sibling reads, so zero cannot pass."""
    reads = sibling_reads(_steps())
    assert len(reads) > 50
    # OMN-20885: the schema-compat job installs the locked omnibase_spi wheel and
    # clones no sibling, so no workflow reads omnibase_spi from git any more. The
    # OCC emitter golden gate was the last workflow to clone onex_change_control.
    assert {r[2] for r in reads} >= set(SIBLINGS) - {
        "omnibase_spi",
        "onex_change_control",
    }


def test_every_sibling_read_is_pinned() -> None:
    unpinned = [r for r in sibling_reads(_steps()) if r[3]]
    assert not unpinned, f"sibling read at a moving ref: {unpinned}"


def test_scan_flags_a_live_branch_read() -> None:
    """Falsifier: the old shapes are reported as unpinned."""
    bad: list[tuple[str, str, dict[str, Any]]] = [
        (
            "w.yml",
            "j",
            {
                "run": "git clone --depth=1 https://github.com/OmniNode-ai/omniclaude.git ../omniclaude"
            },
        ),
        (
            "w.yml",
            "j",
            {
                "uses": "actions/checkout@v4",
                "with": {"repository": "OmniNode-ai/omnibase_infra", "ref": "dev"},
            },
        ),
        (
            "w.yml",
            "j",
            {
                "uses": "OmniNode-ai/omnibase_core/.github/workflows/validate-docs.yml@main"
            },
        ),
        (
            "w.yml",
            "j",
            {
                "run": "git clone --depth=1 --branch dev https://github.com/OmniNode-ai/omnibase_core.git ../omnibase_core"
            },
        ),
    ]
    assert [r[3] for r in sibling_reads(bad)] == [
        "no pinned ref",
        "moving ref",
        "moving ref",
        "no pinned ref",
    ]


def test_lock_derived_clones_read_a_package_the_lock_has() -> None:
    expected = set(LOCK_PACKAGE.values())
    used = set()
    for _, _, step in _steps():
        for m in _LOCK_EXPR.finditer(str(step.get("run", ""))):
            used.add(m["pkg"])
            _lock_version(m["pkg"])
    assert used
    assert used <= expected, used


def test_lock_expression_resolves_to_the_lock_ref() -> None:
    """Dry run: the exact shell expression the workflows run prints the locked ref."""
    cmd = next(
        m.group(0)
        for _, _, s in _steps()
        for m in _LOCK_EXPR.finditer(str(s.get("run", "")))
        if m["pkg"] == "omnibase-core"
    )
    done = subprocess.run(
        ["bash", "-c", f"printf %s {cmd}"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    version, _, dev_tag = _lock_pin("omnibase-core")
    assert done.stdout == (dev_tag or f"v{version}")


# The sibling-release-compat job (OMN-19998) also accepts a uv.lock git source
# pinned to a sibling dev-<UTC>-<sha12> tag, so it writes the ref name, dev tag
# and install spec beside the version and ref every other job writes.
DEV_TAG_JOBS = {("ci.yml", "sibling-release-compat")}


def _pin_lines(
    wf: str,
    job: str,
    infra: tuple[str, str] | tuple[str, str, str],
    core: tuple[str, str] | tuple[str, str, str],
) -> list[str]:
    """The pins step's output lines for (version, ref[, dev tag]) of infra and core."""
    lines = []
    for name, key, (version, ref, *tag) in (
        ("omnibase-infra", "infra", infra),
        ("omnibase-core", "core", core),
    ):
        if (wf, job) not in DEV_TAG_JOBS:
            lines += [f"{key}_version={version}", f"{key}_ref={ref}"]
            continue
        repo = name.replace("-", "_")
        spec = (
            f"{name}=={version}"
            if ref == f"v{version}"
            else f"{name} @ git+https://github.com/OmniNode-ai/{repo}.git@{ref}"
        )
        lines += [
            f"{key}_version={version}",
            f"{key}_ref={ref}",
            f"{key}_ref_name={tag[0] if tag and tag[0] else ref}",
            f"{key}_dev_tag={tag[0] if tag else ''}",
            f"{key}_spec={spec}",
        ]
    return lines


def _infra_pin_steps() -> list[tuple[str, str, dict[str, Any]]]:
    hosted = _hosted_reusables()
    steps = _steps()
    checkouts = [
        (wf, job, step)
        for wf, job, step in steps
        if wf not in hosted
        and (step.get("with") or {}).get("repository") == "OmniNode-ai/omnibase_infra"
    ]
    assert checkouts
    assert {(wf, job) for wf, job, _ in checkouts} >= DEV_TAG_JOBS
    found = []
    for wf, job, checkout in checkouts:
        assert checkout["with"]["ref"] == "${{ steps.pins.outputs.infra_ref }}"
        job_steps = [step for w, j, step in steps if (w, j) == (wf, job)]
        resolvers = [step for step in job_steps if step.get("id") == "pins"]
        assert len(resolvers) == 1, (wf, job)
        assert job_steps.index(resolvers[0]) < job_steps.index(checkout), (wf, job)
        found.append((wf, job, resolvers[0]))
    return found


def _pin_step_env(output: Path) -> dict[str, str]:
    """The environment a pins step is run with: its output file and PATH.

    The step starts ``python3`` by name. Without an exported PATH, an
    interpreter installed as a symlink (the CI runner image) cannot find its own
    standard library. A workflow step always has PATH.
    """
    return {"GITHUB_OUTPUT": str(output), "PATH": os.environ["PATH"]}


def test_infra_checkout_pins_match_lock(tmp_path: Path) -> None:
    for index, (wf, job, pin_step) in enumerate(_infra_pin_steps()):
        output = tmp_path / f"pins-{index}"
        subprocess.run(
            ["bash", "-c", pin_step["run"]],
            cwd=REPO_ROOT,
            env=_pin_step_env(output),
            capture_output=True,
            text=True,
            check=True,
        )
        assert output.read_text().splitlines() == _pin_lines(
            wf,
            job,
            _lock_pin("omnibase-infra"),
            _lock_pin("omnibase-core"),
        ), (wf, job)


@pytest.mark.parametrize("version", ["0.38.71", "0.38.72", "0.38.73"])
@pytest.mark.parametrize("core_dev_tag", [False, True])
def test_every_infra_checkout_resolves_a_new_lock_release(
    tmp_path: Path, version: str, core_dev_tag: bool
) -> None:
    lock = re.sub(
        r'(^name = "omnibase-infra"\nversion = ")[^"]+("\nsource = )[^\n]+',
        lambda match: (
            match[1] + version + match[2] + '{ registry = "https://pypi.org/simple" }'
        ),
        (REPO_ROOT / "uv.lock").read_text(),
        flags=re.M,
    )
    if core_dev_tag:
        lock = re.sub(
            r'(^name = "omnibase-core"\nversion = "[^"]+"\nsource = )[^\n]+',
            lambda match: (
                match[1]
                + '{ git = "https://github.com/OmniNode-ai/omnibase_core.git'
                + "?tag=dev-20261019090050-c330f5a7d597#"
                + "c330f5a7d597"
                + "a" * 28
                + '" }'
            ),
            lock,
            flags=re.M,
        )
    (tmp_path / "uv.lock").write_text(lock)
    for index, (wf, job, pin_step) in enumerate(_infra_pin_steps()):
        output = tmp_path / f"pins-{index}"
        done = subprocess.run(
            ["bash", "-c", pin_step["run"]],
            cwd=tmp_path,
            env=_pin_step_env(output),
            capture_output=True,
            text=True,
        )
        assert done.returncode == 0, (wf, job, done.stdout, done.stderr)
        assert output.read_text().splitlines() == _pin_lines(
            wf,
            job,
            (version, f"v{version}"),
            _lock_pin("omnibase-core", lock),
        ), (wf, job)


@pytest.mark.parametrize(
    "kind", ["missing", "duplicate", "unreleased", "branch_no_commit"]
)
def test_every_infra_checkout_refuses_an_invalid_release_pin(
    tmp_path: Path, kind: str
) -> None:
    core = (
        '[[package]]\nname = "omnibase-core"\nversion = "0.47.39"\n'
        'source = {registry = "https://pypi.org/simple"}\n'
    )
    infra = (
        '[[package]]\nname = "omnibase-infra"\nversion = "0.38.72"\n'
        'source = {registry = "https://pypi.org/simple"}\n'
    )
    if kind == "missing":
        infra = ""
    elif kind == "duplicate":
        infra += infra
    elif kind == "unreleased":
        infra = infra.replace(
            'registry = "https://pypi.org/simple"',
            'git = "https://example.invalid/infra"',
        )
    else:
        infra = infra.replace(
            'registry = "https://pypi.org/simple"',
            'git = "https://github.com/OmniNode-ai/omnibase_infra.git?branch=dev"',
        )
    (tmp_path / "uv.lock").write_text(core + infra)
    for index, (wf, job, pin_step) in enumerate(_infra_pin_steps()):
        output = tmp_path / f"pins-{index}"
        done = subprocess.run(
            ["bash", "-c", pin_step["run"]],
            cwd=tmp_path,
            env=_pin_step_env(output),
            capture_output=True,
            text=True,
        )
        assert done.returncode != 0, (wf, job)
        if (wf, job) in DEV_TAG_JOBS and kind in ("missing", "duplicate"):
            refusal = "exactly one pin is required"
        else:
            refusal = "a released or commit-pinned source is required"
        assert "::error::omnibase-infra: " in done.stdout, (wf, job)
        assert refusal in done.stdout, (wf, job)
        assert not output.exists(), (wf, job)


@pytest.mark.parametrize("package", ["omnibase-infra", "omnibase-core"])
@pytest.mark.parametrize("query", ["rev=" + "a" * 40, "branch=dev", "tag=v1", ""])
def test_every_infra_checkout_accepts_a_commit_pin(
    tmp_path: Path, package: str, query: str
) -> None:
    sha = "a" * 40
    repository = package.replace("-", "_")
    url = f"https://github.com/OmniNode-ai/{repository}.git"
    if query:
        url += f"?{query}"
    url += f"#{sha}"
    lock = ""
    for name, version in (("omnibase-infra", "0.38.73"), ("omnibase-core", "0.47.39")):
        source = (
            f'git = "{url}"'
            if name == package
            else 'registry = "https://pypi.org/simple"'
        )
        lock += (
            f'[[package]]\nname = "{name}"\nversion = "{version}"\n'
            f"source = {{{source}}}\n"
        )
    (tmp_path / "uv.lock").write_text(lock)
    for index, (wf, job, pin_step) in enumerate(_infra_pin_steps()):
        output = tmp_path / f"pins-{index}"
        done = subprocess.run(
            ["bash", "-c", pin_step["run"]],
            cwd=tmp_path,
            env=_pin_step_env(output),
            capture_output=True,
            text=True,
        )
        assert done.returncode == 0, (wf, job, done.stdout, done.stderr)
        expected = _pin_lines(
            wf,
            job,
            ("0.38.73", sha if package == "omnibase-infra" else "v0.38.73"),
            ("0.47.39", sha if package == "omnibase-core" else "v0.47.39"),
        )
        assert output.read_text().splitlines() == expected, (wf, job)
        assert done.stdout.splitlines() == expected, (wf, job)


@pytest.mark.parametrize(
    "source",
    [
        'git = "https://example.invalid/infra#' + "a" * 40 + '"',
        'git = "https://github.com/OmniNode-ai/omnibase_core.git#' + "a" * 40 + '"',
        'git = "https://github.com/OmniNode-ai/omnibase_infra.git#' + "A" * 40 + '"',
        'git = "https://github.com/OmniNode-ai/omnibase_infra.git#' + "a" * 39 + '"',
        'git = "https://github.com/OmniNode-ai/omnibase_infra.git#'
        + "a" * 40
        + '", registry = "https://pypi.org/simple"',
    ],
)
def test_every_infra_checkout_refuses_an_invalid_commit_pin(
    tmp_path: Path, source: str
) -> None:
    (tmp_path / "uv.lock").write_text(
        '[[package]]\nname = "omnibase-core"\nversion = "0.47.39"\n'
        'source = {registry = "https://pypi.org/simple"}\n'
        '[[package]]\nname = "omnibase-infra"\nversion = "0.38.73"\n'
        f"source = {{{source}}}\n"
    )
    for index, (wf, job, pin_step) in enumerate(_infra_pin_steps()):
        output = tmp_path / f"pins-{index}"
        done = subprocess.run(
            ["bash", "-c", pin_step["run"]],
            cwd=tmp_path,
            env=_pin_step_env(output),
            capture_output=True,
            text=True,
        )
        assert done.returncode != 0, (wf, job)
        assert "a released or commit-pinned source is required" in done.stdout, (
            wf,
            job,
        )
        assert not output.exists(), (wf, job)


def test_hosted_reusable_infra_checkouts_pin_a_full_sha() -> None:
    hosted = _hosted_reusables()
    pins = [
        (wf, str((s.get("with") or {}).get("ref", "")))
        for wf, _, s in _steps()
        if wf in hosted
        and str((s.get("with") or {}).get("repository")) == "OmniNode-ai/omnibase_infra"
    ]
    assert pins, "hosted reusables have no omnibase_infra checkouts"
    for wf, ref in pins:
        assert re.fullmatch(r"[0-9a-f]{40}", ref), (
            f"{wf} omnibase_infra checkout must pin a full commit sha: {ref}"
        )


def test_hosted_reusable_classification() -> None:
    hosted = _hosted_reusables()
    assert "route-runner-reusable.yml" in hosted
    assert "ci.yml" not in hosted
