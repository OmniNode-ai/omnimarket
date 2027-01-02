# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A commit of one node file runs the checks of that file, not the repository's suites (OMN-26925).

Measured 2026-12-14 on a loaded lab host, one changed node file: 338 s of commit
hooks and 1,052 s of push hooks, run one after another. Five hooks were 70 percent
of it. Two whole-repository scans (374 s and 135 s) ran at every push beside a
required CI job that runs the same module; a 68-case suite of the host reconciler
(118 s) ran for every file under ``src/``; two projection gates parsed every
contract with the pure-Python YAML loader (31 s and 27 s).

These tests hold the two halves together: a scan leaves the local stages only
while its CI job runs the same module as a strict CI Summary row, and no commit
hook runs a test suite for a change that suite does not cover.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import tarfile
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.handlers.libyaml_loader import load_yaml_text
from omnimarket.nodes.node_contract_projection_check_compute.handlers import (
    check_access,
    check_cursor,
    check_typed_entry,
)
from omnimarket.validators import projection_writer_contract
from scripts.ci.ci_summary_gate import STRICT_GATE_JOBS
from tests.ci.lint_jobs import check_job

pytestmark = [pytest.mark.unit]

REPO_ROOT = Path(__file__).resolve().parents[2]
LOCAL_STAGES = {"pre-commit", "commit", "pre-push", "push"}

# hook id -> (ci.yml job id, the module both run, the baseline both read)
CI_ONLY_SCANS = {
    "check-direct-model-call": (
        "direct-model-call-gate",
        "omnibase_core.nodes.node_direct_model_call_check_effect.runtime_direct_model_call",
        ".onex_ratchets/direct_model_call_baseline.yaml",
    ),
    "effect-bypass-ratchet": (
        "effect-bypass-ratchet",
        "omnimarket.nodes.node_effect_bypass_scan_effect",
        ".onex_ratchets/effect_bypass_ceiling.yaml",
    ),
    "topic-naming-lint": (
        "topic-naming-lint",
        "scripts/validation/lint_topic_names.py",
        "topic_naming_baseline.txt",
    ),
}

# Ordinary changes: a handler and a model no suite hook names. A contract is not one:
# two commit suites (typed command subscriptions, event chains) read every contract.
ORDINARY_FILES = (
    "src/omnimarket/nodes/node_zz_example_compute/handlers/handler_zz_example.py",
    "src/omnimarket/models/zz_example/model_zz_example.py",
)


def _yaml(name: str) -> dict[str, Any]:
    loaded = load_yaml_text((REPO_ROOT / name).read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _hooks() -> dict[str, dict[str, Any]]:
    config = _yaml(".pre-commit-config.yaml")
    return {h["id"]: h for repo in config["repos"] for h in repo["hooks"]}


def _runs_at_commit(hook: dict[str, Any]) -> bool:
    return "pre-commit" in (hook.get("stages") or ["pre-commit"])


def _matches(hook: dict[str, Any], path: str) -> bool:
    if hook.get("always_run"):
        return True
    excluded = re.search(hook.get("exclude", "^$"), path)
    return bool(re.search(hook.get("files", ""), path)) and not excluded


@pytest.mark.parametrize("hook_id", sorted(CI_ONLY_SCANS))
def test_a_scan_that_left_the_local_stages_is_a_strict_ci_job(hook_id: str) -> None:
    job_id, module, baseline = CI_ONLY_SCANS[hook_id]
    hook = _hooks()[hook_id]
    job = check_job(_yaml(".github/workflows/ci.yml"), job_id)
    commands = "\n".join(str(step.get("run", "")) for step in job["steps"])
    local = f"{hook['entry']} {hook.get('args')}"
    for token in str(hook["entry"]).split():  # a wrapper script the entry names
        if token.endswith(".sh") and (REPO_ROOT / token).is_file():
            local += (REPO_ROOT / token).read_text(encoding="utf-8")

    assert not LOCAL_STAGES & set(hook["stages"])
    for text in (local, commands):
        assert module in text
        assert baseline in text
    assert job["name"] in STRICT_GATE_JOBS
    # A job that always runs: a skipped or cancelled conclusion fails CI Summary.
    assert job.get("if", "always()") in (
        None,
        "always()",
        "${{ !github.event.pull_request.draft }}",
        "always() && !github.event.pull_request.draft",
    )


@pytest.mark.parametrize("path", ORDINARY_FILES)
def test_no_commit_hook_runs_a_test_suite_for_an_ordinary_node_file(path: str) -> None:
    suites = [
        hook_id
        for hook_id, hook in _hooks().items()
        if _runs_at_commit(hook)
        and re.search(r"\bpytest\b", str(hook.get("entry", "")))
        and _matches(hook, path)
    ]
    assert suites == [], (
        f"{suites} run a test suite at every commit that touches {path}. Name the "
        "files the suite covers in the hook's `files`, or run it in ci.yml."
    )


def test_the_retirement_suite_still_runs_for_what_it_covers_and_in_ci() -> None:
    hook = _hooks()["retired-repository-reconcile"]
    assert _runs_at_commit(hook)
    for path in (
        "src/omnimarket/nodes/node_host_reconcile_effect/handlers/retired_repositories.py",
        "src/omnimarket/nodes/node_host_reconcile_effect/contract.yaml",
        "src/omnimarket/handlers/repository_retirement_policy.py",
        "src/omnimarket/models/model_repository_retirement.py",
        "src/omnimarket/models/model_host_reconcile.py",
        "scripts/sync_example.sh",
        "repos.yaml",
        "tests/test_host_reconcile_effect.py",
        "tests/test_retired_repository_reconcile.py",
    ):
        assert _matches(hook, path), path

    lint = _yaml(".github/workflows/ci.yml")["jobs"]
    runs = {
        job_id: job
        for job_id, job in lint.items()
        for step in job.get("steps", [])
        if str(step.get("run", "")).strip() == hook["entry"]
    }
    assert runs, "ci.yml no longer runs the hook's own command"
    assert all(job_id in lint["lint"]["needs"] for job_id in runs)
    assert "lint" in STRICT_GATE_JOBS


def test_normalization_symmetry_runs_for_the_tree_it_reads() -> None:
    hook = _hooks()["normalization-symmetry"]
    assert _runs_at_commit(hook)
    assert _matches(hook, "src/omnimarket/events/topics.py")
    assert not _matches(hook, "contracts/OMN-1.yaml")


def test_the_projection_gates_read_contracts_with_the_libyaml_loader() -> None:
    for module in (
        check_access,
        check_cursor,
        check_typed_entry,
        projection_writer_contract,
    ):
        assert module.load_yaml_text is load_yaml_text, module.__name__
        source = Path(str(module.__file__)).read_text(encoding="utf-8")
        assert "yaml.safe_load" not in source
    assert load_yaml_text("a: [1, b]") == yaml.safe_load("a: [1, b]")


# A stand-in for `uv run mypy`: it reports whether the worktree had a cache to start
# from, leaves one, and fails when the tree holds a file named `bad`. Beside the run
# log it records, for each run, the cache it starts from and the stored seed then.
_FAKE_UV = """#!/bin/sh
seed="$(git rev-parse --git-common-dir)/onex-mypy-cache.tar"
cache="$(cat .mypy_cache/meta 2>/dev/null || echo none)"
stored="$(tar -xOf "$seed" .mypy_cache/meta 2>/dev/null || echo none)"
echo "$cache:$stored" >> "$RUN_LOG.starts"
[ -f .mypy_cache/meta ] && echo seeded >> "$RUN_LOG" || echo cold >> "$RUN_LOG"
mkdir -p .mypy_cache && echo x > .mypy_cache/meta
[ ! -e bad ] || exit 3
"""


def _type_check(
    worktree: Path, tools: Path, log: Path, mypy_cache_dir: str = ""
) -> int:
    env = scrub_git_location_env(os.environ)
    env["MYPY_CACHE_DIR"] = mypy_cache_dir
    env.update(PATH=f"{tools}{os.pathsep}{env['PATH']}", RUN_LOG=str(log))
    argv = shlex.split(_hooks()["mypy-type-check"]["entry"])
    return subprocess.run(argv, cwd=worktree, env=env, check=False).returncode


def test_a_new_worktree_starts_the_type_check_from_the_last_passing_cache(
    tmp_path: Path,
) -> None:
    tools, log = tmp_path / "tools", tmp_path / "runs.log"
    tools.mkdir()
    (tools / "uv").write_text(_FAKE_UV, encoding="utf-8")
    (tools / "uv").chmod(0o755)
    clone = tmp_path / "clone"

    def git(*args: str) -> None:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
        subprocess.run(
            ["git", *identity, *args],
            cwd=clone,
            env=scrub_git_location_env(os.environ),
            check=True,
        )

    clone.mkdir()
    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "seed")
    for name in ("failing", "first", "second"):
        git("worktree", "add", "-q", "--detach", str(tmp_path / name))
    seed = clone / ".git" / "onex-mypy-cache.tar"

    (tmp_path / "failing" / "bad").touch()
    assert _type_check(tmp_path / "failing", tools, log) == 3  # the verdict is mypy's
    assert not seed.exists()  # a failing run never becomes another worktree's start
    assert _type_check(tmp_path / "first", tools, log) == 0
    assert seed.is_file()
    assert _type_check(tmp_path / "second", tools, log) == 0
    assert log.read_text().split() == ["cold", "cold", "seeded"]
    assert sorted(p.name for p in seed.parent.glob("onex-mypy-cache*")) == [seed.name]
    seed.write_text("not an archive", encoding="utf-8")
    git("worktree", "add", "-q", "--detach", str(tmp_path / "third"))
    assert (
        _type_check(tmp_path / "third", tools, log) == 0
    )  # a broken seed costs time only
    assert log.read_text().split()[-1] == "cold"


def _plant_seed(seed: Path, staging: Path, marker: str, mtime: float) -> None:
    staging.mkdir(exist_ok=True)
    (staging / "meta").write_text(marker, encoding="utf-8")
    with tarfile.open(seed, "w") as archive:
        archive.add(staging, arcname=".mypy_cache")
    os.utime(seed, (mtime, mtime))


def _seed_marker(seed: Path) -> str:
    with tarfile.open(seed) as archive:
        member = archive.extractfile(".mypy_cache/meta")
        assert member is not None
        return member.read().decode().strip()


_BASE_TIME = 1_700_000_000
# Each run of the stand-in, as `<cache it starts from>:<stored seed at that moment>`.
_REMADE_FIRST = ["planted:planted", "x:x"]  # the remake run, then the check
_SEED_USED = ["planted:planted"]


@pytest.mark.parametrize(
    ("seed_past_base", "head_past_base", "base_ref", "mypy_cache_dir", "starts"),
    [
        (-3600, 0, True, "", _REMADE_FIRST),
        (60, 0, True, "", _SEED_USED),
        (0, 0, True, "", _SEED_USED),
        (60, 7200, True, "", _SEED_USED),
        (-3600, 7200, True, "", _REMADE_FIRST),
        (60, 0, False, "", _SEED_USED),
        (-3600, 0, True, "pool", _SEED_USED),
    ],
    ids=[
        "older-than-base-is-remade-before-the-check",
        "newer-than-base-is-kept",
        "as-old-as-base-is-kept",
        "head-ahead-of-base-keeps-a-current-seed",
        "head-ahead-of-base-remakes-a-stale-seed",
        "unreadable-base-does-not-hold-up-the-check",
        "unused-cache-is-not-saved",
    ],
)
def test_mypy_cache_seed_older_than_the_base_is_remade_before_the_check_uses_it(
    tmp_path: Path,
    seed_past_base: int,
    head_past_base: int,
    base_ref: bool,
    mypy_cache_dir: str,
    starts: list[str],
) -> None:
    tools, log = tmp_path / "tools", tmp_path / "runs.log"
    tools.mkdir()
    (tools / "uv").write_text(_FAKE_UV, encoding="utf-8")
    (tools / "uv").chmod(0o755)
    clone = tmp_path / "clone"

    def commit(where: Path, committed: int) -> None:
        # The author time is far older than the commit time, as after a rebase.
        dates = {
            "GIT_AUTHOR_DATE": f"@{committed - 86400} +0000",
            "GIT_COMMITTER_DATE": f"@{committed} +0000",
        }
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
        subprocess.run(
            ["git", *identity, "commit", "-q", "--allow-empty", "-m", "c"],
            cwd=where,
            env={**scrub_git_location_env(os.environ), **dates},
            check=True,
        )

    def git(*args: str) -> None:
        subprocess.run(
            ["git", *args],
            cwd=clone,
            env=scrub_git_location_env(os.environ),
            check=True,
        )

    clone.mkdir()
    git("init", "-q")
    commit(clone, _BASE_TIME)
    if base_ref:
        git("update-ref", "refs/remotes/origin/dev", "HEAD")
    worktree = tmp_path / "worktree"
    git("worktree", "add", "-q", "--detach", str(worktree))
    if head_past_base:
        commit(worktree, _BASE_TIME + head_past_base)
    seed = clone / ".git" / "onex-mypy-cache.tar"
    _plant_seed(seed, tmp_path / "staging", "planted", _BASE_TIME + seed_past_base)

    assert _type_check(worktree, tools, log, mypy_cache_dir) == 0
    assert Path(f"{log}.starts").read_text().split() == starts
    remade = starts == _REMADE_FIRST or not base_ref
    assert _seed_marker(seed) == ("x" if remade else "planted")


def test_mypy_cache_seed_is_not_replaced_by_a_failing_remake(tmp_path: Path) -> None:
    tools, log = tmp_path / "tools", tmp_path / "runs.log"
    tools.mkdir()
    (tools / "uv").write_text(_FAKE_UV, encoding="utf-8")
    (tools / "uv").chmod(0o755)
    clone = tmp_path / "clone"

    def git(*args: str) -> None:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
        subprocess.run(
            ["git", *identity, *args],
            cwd=clone,
            env=scrub_git_location_env(os.environ),
            check=True,
        )

    clone.mkdir()
    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "base")
    git("update-ref", "refs/remotes/origin/dev", "HEAD")
    worktree = tmp_path / "worktree"
    git("worktree", "add", "-q", "--detach", str(worktree))
    (worktree / "bad").touch()
    seed = clone / ".git" / "onex-mypy-cache.tar"
    _plant_seed(seed, tmp_path / "staging", "planted", 0)

    assert _type_check(worktree, tools, log) == 3  # the verdict is the check's
    assert Path(f"{log}.starts").read_text().split() == [
        "planted:planted",
        "x:planted",
    ]
    assert _seed_marker(seed) == "planted"
