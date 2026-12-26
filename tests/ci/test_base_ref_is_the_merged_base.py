# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A CI step that compares a pull request with its base uses the commit the checked-out merge was made on (OMN-28399).

The shell lines that choose the base are read out of ``.github/workflows/ci.yml`` and run in a small repository: a base
commit, a pull request commit, the merge of both (what CI checks out) and then a newer commit on the base branch.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.nodes.node_broker_acl_reconcile_effect import (
    runtime_broker_acl_coverage_gate as coverage_gate,
)
from tests.ci.lint_jobs import lint_steps

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]
_BROKER_STEP = "Broker permission coverage gate (OMN-24005)"
_STEPS = (
    "Contract overlay boundary gate (changed contracts)",
    "Contract lab surface gate (changed nodes)",
    _BROKER_STEP,
    "Seam field diff gate (OMN-24121)",
)
_NODES_DIR = "src/omnimarket/nodes"
_MOVER_OLD = "onex.evt.omnimarket.alpha-loaded.v1"
_MOVER_NEW = "onex.evt.omnimarket.alpha-reloaded.v1"
_OWN = "onex.evt.omnimarket.beta-completed.v1"


@dataclass(frozen=True)
class _Checkout:
    """A clone checked out on the merge commit, whose origin has moved its base branch since."""

    root: Path
    merge_base_commit: str
    newest_base_commit: str


def _git(root: Path, *args: str) -> str:
    completed = subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            f"core.hooksPath={os.devnull}",
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    )
    return completed.stdout.strip()


def _commit_node(root: Path, node: str, publish: list[str]) -> str:
    """Write one node contract that publishes ``publish`` and commit it; return the commit."""
    target = root / _NODES_DIR / node
    target.mkdir(parents=True, exist_ok=True)
    document = {"name": node, "event_bus": {"publish_topics": publish}}
    (target / "contract.yaml").write_text(yaml.safe_dump(document), encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", f"{node} {publish}")
    return _git(root, "rev-parse", "HEAD")


def _choose_base_lines(step_name: str) -> str:
    """The ``if ... fi`` lines of the step's script that choose ``REF``."""
    workflow = yaml.safe_load(
        (_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    )
    scripts = [s["run"] for s in lint_steps(workflow) if s.get("name") == step_name]
    assert len(scripts) == 1, f"expected one step named {step_name!r}"
    lines = scripts[0].splitlines()
    start = lines.index('if [ -n "$BASE_REF" ]; then')
    end = lines.index("fi", start)
    return "\n".join(lines[start : end + 1])


def _run_step_lines(
    step_name: str, root: Path, base_ref: str
) -> subprocess.CompletedProcess[str]:
    """Run the step's lines as the runner does (``bash -e``) and print the chosen commit last."""
    script = f'{_choose_base_lines(step_name)}\ngit rev-parse "$REF^{{commit}}"\n'
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-c", script],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
        env={**scrub_git_location_env(os.environ), "BASE_REF": base_ref},
    )


def _chosen_base(step_name: str, root: Path) -> str:
    completed = _run_step_lines(step_name, root, "dev")
    assert completed.returncode == 0, completed.stdout + completed.stderr
    return completed.stdout.strip().splitlines()[-1]


@pytest.fixture
def merged_checkout(tmp_path: Path) -> Callable[[], _Checkout]:
    """Build the repository; the newer base commit moves one topic and adds the pull request's own one."""

    def build() -> _Checkout:
        origin = tmp_path / "origin"
        origin.mkdir()
        _git(origin, "init", "-q", "-b", "dev")
        _commit_node(origin, "node_mover_effect", [_MOVER_OLD])
        base = _commit_node(origin, "node_own_effect", [])
        _git(origin, "switch", "-q", "-c", "change")
        _commit_node(origin, "node_own_effect", [_OWN])
        _git(origin, "switch", "-q", "-c", "merge", "dev")
        _git(origin, "merge", "-q", "--no-ff", "-m", "merge change", "change")
        merge = _git(origin, "rev-parse", "HEAD")
        _git(origin, "switch", "-q", "dev")
        _commit_node(origin, "node_mover_effect", [_MOVER_NEW])
        newest = _commit_node(origin, "node_own_effect", [_OWN])
        clone = tmp_path / "checkout"
        _git(tmp_path, "clone", "-q", str(origin), str(clone))
        _git(clone, "switch", "-q", "--detach", merge)
        assert _git(clone, "rev-parse", "HEAD^1") == base
        return _Checkout(clone, base, newest)

    return build


@pytest.mark.parametrize("step_name", _STEPS)
def test_moving_base_step_takes_the_commit_the_merge_was_made_on(
    step_name: str, merged_checkout: Callable[[], _Checkout]
) -> None:
    checkout = merged_checkout()
    chosen = _chosen_base(step_name, checkout.root)
    assert chosen != checkout.newest_base_commit, (
        f"{step_name}: chose the base branch as it is now, not the merge's first parent"
    )
    assert chosen == checkout.merge_base_commit, step_name


def test_own_change_refused_with_the_base_the_workflow_chooses(
    merged_checkout: Callable[[], _Checkout], capsys: pytest.CaptureFixture[str]
) -> None:
    """The base branch gained the same use after the merge was made; the pull request's ungranted use is still refused,
    and the topic another change moved meanwhile is not judged."""
    checkout = merged_checkout()
    base = _chosen_base(_BROKER_STEP, checkout.root)
    code = coverage_gate.main(["--base-ref", base, "--repo-root", str(checkout.root)])
    out = capsys.readouterr().out
    assert code == 1, out
    assert f"node_own_effect publish: {_OWN}" in out
    assert "node_mover_effect" not in out
    assert "1 topic uses added" in out


@pytest.mark.parametrize("step_name", _STEPS)
@pytest.mark.parametrize("base_ref", ["unrelated", "no-such-branch"])
def test_step_fails_and_says_so_when_git_gives_no_base(
    step_name: str, base_ref: str, merged_checkout: Callable[[], _Checkout]
) -> None:
    checkout = merged_checkout()
    origin = checkout.root.parent / "origin"
    _git(origin, "switch", "-q", "--orphan", "unrelated")
    _git(origin, "commit", "-q", "--allow-empty", "-m", "no shared history")
    completed = _run_step_lines(step_name, checkout.root, base_ref)
    assert completed.returncode != 0, completed.stdout
    assert "there is no base to compare with" in completed.stdout
