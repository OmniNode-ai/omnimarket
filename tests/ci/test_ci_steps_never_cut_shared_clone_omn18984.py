# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A workflow step run word for word in a worktree never cuts the shared clone short (OMN-18984).

A fetch with a depth limit typed in any worktree marks the whole shared repository shallow,
and every other worktree of it then has no merge base with its base branch. The steps that
fetch a base commit are taken out of the workflow files and run with real git in
repositories made here.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import NamedTuple

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

pytestmark = pytest.mark.unit

_GITHUB = Path(__file__).resolve().parents[2] / ".github"
_BASE_FETCH = re.compile(
    r'\bfetch\b[^\n]*\borigin "\$\{?(?:base|base_sha|BASE_SHA)\}?"'
)
_GIT_SETTINGS = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
}
_UNREACHABLE = "deadbeef" * 5
_NO_BASE_NOTE = "no base revision on this event"

_PIN = ("ci.yml", "GitHub Actions pin check")
_GOLDEN = ("ci.yml", "Golden-chain coverage gate")
_DELETION = ("ci.yml", "Test-deletion parity-receipt gate (OMN-19712)")
_WRITE_PATH = ("ci.yml", "Projection write-path real-DB gate (OMN-15909)")
_CHANGED = ("ci.yml", "Compute changed files")
_MIGRATIONS = (
    "ci.yml",
    "Every node migration this change adds is in the pinned omnibase_infra release",
)
_RANGE = ("state-coverage-gate.yml", "Resolve immutable validation range")
_HONESTY = ("receipt-honesty.yml", "Identify changed DoD receipt YAMLs")
_VENDORED = (
    "node-migration-vendor-parity-gate.yml",
    "Verify every changed node migration is already vendored",
)

# What each step does with a base that no remote holds: the steps that stop today still stop.
_STOPS_ON_UNREACHABLE = {_CHANGED, _MIGRATIONS, _RANGE}
_STEPS = (
    _PIN,
    _GOLDEN,
    _DELETION,
    _WRITE_PATH,
    _CHANGED,
    _MIGRATIONS,
    _RANGE,
    _HONESTY,
    _VENDORED,
)


def unguarded_depth_fetches(script: str) -> list[str]:
    """The logical lines of a step script that fetch with a depth and lack the guard."""
    logical: list[str] = []
    current = ""
    for physical in script.splitlines():
        if physical.rstrip().endswith("\\"):
            current += physical.rstrip()[:-1]
        else:
            current += physical
            logical.append(current)
            current = ""
    if current:
        logical.append(current)
    logical = [line for line in logical if line.lstrip()[:1] != "#"]
    depth = re.compile(r"--(?:depth|deepen|shallow-since|shallow-exclude)(?=[= \t])")
    subcommand = re.compile(r"\b(fetch|pull|submodule)\b")
    offenders: list[str] = []
    for index, line in enumerate(logical):
        offending: tuple[int, int] | None = None
        for git_match in re.finditer(r"\bgit\b", line):
            sub = subcommand.search(line, git_match.end())
            if sub is None:
                continue
            if depth.search(line, sub.end()):
                offending = (git_match.start(), sub.start())
                break
        if offending is None:
            continue
        git_start, sub_start = offending
        prefix = line[:sub_start]
        guard = re.search(r"\bcat-file\s+-e\b", prefix)
        if guard is not None and "||" in prefix[guard.end() :]:
            continue
        c_match = re.search(r"-C\s+(\S+)", line[git_start:sub_start])
        if c_match is not None:
            target = c_match.group(1).strip("\"'")
            upto = (
                "\n".join(logical[:index]) + ("\n" if index else "") + line[:sub_start]
            )
            allowed = False
            for init_match in re.finditer(r"\bgit\s+init\b", upto):
                rest = re.split(
                    r"&&|\|\||;|\||\n", upto[init_match.end() :], maxsplit=1
                )[0]
                tokens = [t.strip("\"'") for t in rest.split()]
                tokens = [t for t in tokens if t]
                if tokens and not tokens[-1].startswith("-") and tokens[-1] == target:
                    allowed = True
                    break
            if allowed:
                continue
        offenders.append(line.strip())
    return offenders


def _run_scripts() -> list[tuple[str, str, str]]:
    """(file name, step name, script) of every run step of every workflow and local action."""
    found: list[tuple[str, str, str]] = []
    paths = sorted(_GITHUB.glob("workflows/*.y*ml")) + sorted(
        _GITHUB.glob("actions/**/*.y*ml")
    )
    for path in paths:
        document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        jobs = list((document.get("jobs") or {}).values())
        jobs.append(document.get("runs") or {})
        for job in jobs:
            for step in job.get("steps") or []:
                if "run" in step:
                    found.append((path.name, str(step.get("name", "")), step["run"]))
    return found


def _base_fetch_steps() -> dict[tuple[str, str], str]:
    return {
        (file, name): script
        for file, name, script in _run_scripts()
        if _BASE_FETCH.search(script)
    }


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=True,
        env={**scrub_git_location_env(os.environ), **_GIT_SETTINGS},
    )
    return done.stdout.strip()


def _commit(repo: Path, text: str) -> str:
    (repo / "a.txt").write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "--quiet", "-m", text)
    return _git(repo, "rev-parse", "HEAD")


class _Lane(NamedTuple):
    origin: Path
    worktree: Path
    held: str


def _lane(root: Path) -> _Lane:
    """An origin, a whole clone of it and a worktree of that clone, as a lane has."""
    origin = root / "origin"
    origin.mkdir()
    _git(origin, "init", "--quiet", "--initial-branch=dev")
    _commit(origin, "1")
    held = _commit(origin, "2")
    _commit(origin, "3")
    clone = root / "clone"
    _git(root, "clone", "--quiet", f"file://{origin}", str(clone))
    worktree = root / "worktree"
    _git(clone, "worktree", "add", "--quiet", "-b", "lane", str(worktree))
    _commit(worktree, "lane work")
    return _Lane(origin, worktree, held)


def _run_step(
    key: tuple[str, str], lane: _Lane, base: str, root: Path
) -> subprocess.CompletedProcess[str]:
    """Run one step as a pull request run would, with ``uv`` replaced by an echo."""
    script = _base_fetch_steps()[key]
    values = {
        "github.event_name": "pull_request",
        "github.event.pull_request.base.sha": base,
        "github.event.pull_request.head.sha": _git(lane.worktree, "rev-parse", "HEAD"),
    }
    script = re.sub(
        r"\$\{\{\s*(.*?)\s*\}\}", lambda m: values.get(m.group(1), "x"), script
    )
    stubs = root / "stubs"
    stubs.mkdir(exist_ok=True)
    echo = stubs / "uv"
    echo.write_text('#!/bin/sh\necho "uv $*"\n', encoding="utf-8")
    echo.chmod(0o755)
    env = {**scrub_git_location_env(os.environ), **_GIT_SETTINGS}
    env.update(
        PATH=f"{stubs}{os.pathsep}{env['PATH']}",
        GITHUB_EVENT_NAME="pull_request",
        EVENT_NAME="pull_request",
        PR_BASE=base,
        MQ_BASE="",
        PR_HEAD_SHA=values["github.event.pull_request.head.sha"],
        PR_BASE_SHA=base,
        BASE_SHA=base,
        HEAD_SHA=values["github.event.pull_request.head.sha"],
        ACTION_PINS_CORE="core",
        INFRA_DIR=str(lane.worktree),
        INFRA_REF_NAME="tag",
        GITHUB_OUTPUT=str(root / "output"),
        GITHUB_STEP_SUMMARY=str(root / "summary"),
    )
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-c", script],
        cwd=lane.worktree,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


def _whole(worktree: Path) -> bool:
    return _git(worktree, "rev-parse", "--is-shallow-repository") == "false"


def test_every_step_that_fetches_a_base_is_run_here() -> None:
    assert set(_base_fetch_steps()) == set(_STEPS)


@pytest.mark.parametrize("key", _STEPS, ids=lambda key: key[1])
def test_a_clone_that_holds_the_base_stays_whole(
    key: tuple[str, str], tmp_path: Path
) -> None:
    lane = _lane(tmp_path)
    before = _git(lane.worktree, "merge-base", "HEAD", "origin/dev")
    count = _git(lane.worktree, "rev-list", "--count", "HEAD")

    done = _run_step(key, lane, lane.held, tmp_path)

    assert done.returncode == 0, done.stderr
    assert _whole(lane.worktree)
    assert _git(lane.worktree, "rev-list", "--count", "HEAD") == count
    assert _git(lane.worktree, "merge-base", "HEAD", "origin/dev") == before
    if key == _PIN:
        assert f"--ratchet-base-ref {lane.held}" in done.stdout


@pytest.mark.parametrize("key", _STEPS, ids=lambda key: key[1])
def test_a_clone_that_lacks_the_base_gets_it_and_stays_whole(
    key: tuple[str, str], tmp_path: Path
) -> None:
    lane = _lane(tmp_path)
    missing = _commit(lane.origin, "4")

    done = _run_step(key, lane, missing, tmp_path)

    assert _git(lane.worktree, "cat-file", "-t", missing) == "commit"
    assert _whole(lane.worktree)
    assert done.returncode == 0, done.stderr
    if key == _PIN:
        assert f"--ratchet-base-ref {missing}" in done.stdout


@pytest.mark.parametrize("key", _STEPS, ids=lambda key: key[1])
def test_an_unreachable_base_is_answered_as_before(
    key: tuple[str, str], tmp_path: Path
) -> None:
    lane = _lane(tmp_path)

    done = _run_step(key, lane, _UNREACHABLE, tmp_path)

    assert (done.returncode != 0) is (key in _STOPS_ON_UNREACHABLE), done.stderr
    assert _whole(lane.worktree)
    if key == _PIN:
        assert _NO_BASE_NOTE in done.stdout
        assert "--ratchet-base-ref" not in done.stdout


def test_no_step_fetches_with_a_depth_unguarded() -> None:
    offenders = [
        f"{file}: {name}: {line}"
        for file, name, script in _run_scripts()
        for line in unguarded_depth_fetches(script)
    ]

    assert offenders == []


@pytest.mark.parametrize(
    "script",
    [
        'git fetch --depth=1 origin "$sha"',
        'git fetch --no-tags --depth 1 origin "$sha" 2>/dev/null || true',
        "git fetch --deepen=5 origin dev",
        "git fetch --shallow-since=2026-01-01 origin dev",
        "git pull --depth=1 origin dev",
        'git -C "$clone" -c "a.b=c" \\\n  fetch -q --depth 1 origin "$ref"',
        'git init "$other"\ngit -C "$clone" fetch --depth=1 origin "$ref"',
        'git cat-file -e "$sha^{commit}" && git fetch --depth=1 origin "$sha"',
        "if true; then\n  git fetch --depth=200 origin dev || true\nfi",
    ],
)
def test_a_depth_fetch_without_the_guard_is_named(script: str) -> None:
    assert len(unguarded_depth_fetches(script)) == 1


@pytest.mark.parametrize(
    "script",
    [
        'git clone --depth=1 --branch "$tag" https://example.invalid/r.git ../r',
        'git fetch --no-tags origin "$sha"',
        "git fetch --unshallow origin",
        '# git fetch --depth=1 origin "$sha"',
        'git cat-file -e "$sha^{commit}" 2>/dev/null || git fetch --depth=1 origin "$sha"',
        'git init "$1" \\\n && git -C "$1" fetch --depth=1 origin "$3"',
        'git init -q "$T/target"\ngit -C "$T/target" fetch -q --depth 1 "$url" "$ref"',
    ],
)
def test_a_guarded_fetch_or_a_folder_of_its_own_is_allowed(script: str) -> None:
    assert unguarded_depth_fetches(script) == []
