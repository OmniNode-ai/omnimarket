# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pin whole-tree CI counterparts for OMN-19612's staged-file hooks.

commit 4d0068508 ("perf(pre-commit): scope validators to staged files")
moved eight local pre-commit hooks from pass_filenames: false (whole tree,
every commit) to pass_filenames: true (only the staged diff), for commit
speed. Whole-tree enforcement still has to happen somewhere or a violation
sitting outside the staged diff is never caught again.

It already does, for every one of the eight, in two existing CI jobs:
`lint` in ci.yml (STRICT_GATE_JOBS in scripts/ci/ci_summary_gate.py) and
`handler-event-type-source` in contract-topic-closure.yml (asserted via the
CI Summary's Layer-4 EXPECTED_EXTERNAL_CONTEXTS). This module pins that
coverage so it cannot silently regress, and asserts the shape generically
(every pass_filenames: true hook needs a counterpart) so a NEW staged-scoped
hook with no whole-tree run also fails, rather than only re-checking this
specific list forever.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from scripts.ci.ci_summary_gate import (
    EXPECTED_EXTERNAL_CONTEXTS,
    SOFT_ALLOWLIST,
    STRICT_GATE_JOBS,
)
from tests.ci.lint_jobs import job_with_lint_steps

pytestmark = [pytest.mark.unit]

REPO_ROOT = Path(__file__).resolve().parents[2]
PRECOMMIT_CONFIG = REPO_ROOT / ".pre-commit-config.yaml"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
TOPIC_CLOSURE_WORKFLOW = (
    REPO_ROOT / ".github" / "workflows" / "contract-topic-closure.yml"
)

# hook_id -> (workflow file, job_id, required-fragment(s) that must appear in
# that job's run: commands). The fragment proves the whole-tree run is still
# wired to the SAME underlying check, not just present under the same name.
BACKSTOPS: dict[str, tuple[Path, str, tuple[str, ...]]] = {
    # OMN-21940: the hook is omnibase_core's check-release-identity, handed the staged
    # paths; the whole-tree counterpart is the release-identity-gate job, which runs
    # the same core runtime against the pull request base.
    "check-release-identity": (
        CI_WORKFLOW,
        "release-identity-gate",
        ("runtime_release_identity_check",),
    ),
    "handler-event-type-source": (
        TOPIC_CLOSURE_WORKFLOW,
        "handler-event-type-source",
        ("omnimarket.validators.handler_event_type_source",),
    ),
    "aiokafka-construction-auth": (
        CI_WORKFLOW,
        "lint",
        ("scripts/ci/check_aiokafka_construction_auth.py",),
    ),
    "projection-dlq-path": (
        CI_WORKFLOW,
        "lint",
        ("runtime_projection_contract_check --rule dlq",),
    ),
    "github-token-env-gate": (
        CI_WORKFLOW,
        "lint",
        ("scripts/ci/check_github_token_env_reads.py",),
    ),
    "delegation-env-read-gate": (
        CI_WORKFLOW,
        "lint",
        ("scripts/ci/check_delegation_env_reads.py",),
    ),
    "watchdog-topic-authority-gate": (
        CI_WORKFLOW,
        "lint",
        ("scripts/ci/check_watchdog_topic_authority.py",),
    ),
    "validate-no-env-fallbacks": (
        CI_WORKFLOW,
        "lint",
        ("scripts/validation/validate_no_env_fallbacks.py",),
    ),
    "contract-overlay-boundary": (
        CI_WORKFLOW,
        "lint",
        ("scripts/validation/validate_contract_overlay_boundary.py",),
    ),
    # OMN-28118: the hook judges the node directories of the staged files; the
    # lint step judges every node directory changed against the pull request base.
    "contract-lab-surface": (
        CI_WORKFLOW,
        "lint",
        ("node_lab_proof_judge_compute contract-surface --changed-since",),
    ),
    "ruff-format": (
        CI_WORKFLOW,
        "lint",
        ("ruff format --check src/ tests/",),
    ),
    "ruff": (
        CI_WORKFLOW,
        "lint",
        ("ruff check src/ tests/",),
    ),
}

# Jobs whose check-run only ever appears through CI Summary's Layer-4
# EXPECTED_EXTERNAL_CONTEXTS assertion (they live in a workflow file the
# in-run poller layers 1-3 never see) rather than STRICT_GATE_JOBS.
EXTERNAL_REQUIRED_JOBS = frozenset({"handler-event-type-source"})

# These were already pass_filenames: true before commit 4d0068508
# ("perf(pre-commit): scope validators to staged files (OMN-19612)") -- not
# moved to staged scope by this PR, so a whole-tree backstop for them is out
# of scope here. Recorded explicitly so a real new gap cannot hide behind
# "it was probably already like that".
PRE_EXISTING_STAGED_HOOKS = frozenset(
    {
        "check-no-faked-boundary",
        "entry-point-format",
        "operation-match-requires-operation",
        "reject-deploy-gate-skip-token",
        "shell-hygiene",
    }
)


def _load_yaml(path: Path) -> dict:
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), f"{path.name} did not parse to a mapping"
    return loaded


def _staged_scoped_hook_ids() -> set[str]:
    """Hooks that receive staged paths or read the staged diff from Git."""
    config = _load_yaml(PRECOMMIT_CONFIG)
    ids: set[str] = set()
    for repo in config["repos"]:
        for hook in repo.get("hooks", []):
            stages = hook.get("stages", config.get("default_stages", ["pre-commit"]))
            if "pre-commit" not in stages:
                continue
            # The contract hook reads the index so it can also check deletions.
            reads_index = (
                hook["id"] == "contract-lab-surface"
                and hook.get("pass_filenames") is False
                and hook.get("always_run") is True
                and hook.get("entry", "").endswith(
                    "omnimarket.nodes.node_lab_proof_judge_compute contract-surface --staged"
                )
            )
            if hook.get("pass_filenames") is True or reads_index:
                ids.add(str(hook["id"]))
    return ids


def _job(workflow_path: Path, job_id: str) -> dict:
    workflow = _load_yaml(workflow_path)
    jobs = workflow["jobs"]
    assert job_id in jobs, f"{workflow_path.name} has no `{job_id}` job"
    return job_with_lint_steps(workflow, job_id)


def _commands(workflow_path: Path, job_id: str) -> str:
    return "\n".join(
        str(step.get("run", "")) for step in _job(workflow_path, job_id)["steps"]
    )


def _pull_request_trigger(workflow_path: Path) -> dict:
    workflow = _load_yaml(workflow_path)
    triggers = workflow[True] if True in workflow else workflow["on"]
    return triggers.get("pull_request") or {}


# OMN-17427: hooks whose whole-tree counterpart is a caller workflow job that
# runs the exported hook's own reusable workflow (pinned by the hook's revision)
# on every pull request, rather than a job with run: steps.
WORKFLOW_BACKSTOPS: dict[str, str] = {
    "public-repo-hygiene": "public-repo-hygiene.yml",
    "deployment-config": "public-repo-hygiene.yml",
}


def test_every_staged_scoped_hook_has_a_declared_backstop() -> None:
    staged = _staged_scoped_hook_ids()
    assert staged, "expected at least one staged-file-scoped hook"
    missing = (
        staged - set(BACKSTOPS) - set(WORKFLOW_BACKSTOPS) - PRE_EXISTING_STAGED_HOOKS
    )
    assert not missing, (
        f"these staged-scoped hooks have no declared whole-tree backstop: {sorted(missing)}"
    )
    assert set(BACKSTOPS) | set(WORKFLOW_BACKSTOPS) <= staged, (
        "a BACKSTOPS entry no longer names a staged-scoped hook -- prune it"
    )


@pytest.mark.parametrize("hook_id", WORKFLOW_BACKSTOPS)
def test_workflow_backstop_runs_the_same_reusable_on_every_pull_request(
    hook_id: str,
) -> None:
    workflow_path = REPO_ROOT / ".github" / "workflows" / WORKFLOW_BACKSTOPS[hook_id]
    job = _job(workflow_path, "public-repo-hygiene")
    assert job.get("if") in (None, "always()")
    assert job.get("continue-on-error") is not True
    assert "pull_request" in (
        _load_yaml(workflow_path).get(True) or _load_yaml(workflow_path)["on"]
    )
    config = _load_yaml(PRECOMMIT_CONFIG)
    revs = {
        repo["rev"].split()[0]
        for repo in config["repos"]
        for hook in repo.get("hooks", [])
        if hook.get("id") == hook_id
    }
    assert len(revs) == 1
    rev = revs.pop()
    assert re.fullmatch(r"dev-\d{14}-[0-9a-f]{12}", rev), (
        f"{hook_id} must pin a first-party dev-merge tag"
    )
    assert str(job["uses"]).endswith(f"@{rev}"), (
        f"{hook_id} caller and hook are not at one revision"
    )


@pytest.mark.parametrize(("hook_id", "backstop"), BACKSTOPS.items())
def test_whole_tree_counterpart_is_present_and_fail_closed(
    hook_id: str, backstop: tuple[Path, str, tuple[str, ...]]
) -> None:
    workflow_path, job_id, fragments = backstop
    job = _job(workflow_path, job_id)
    commands = _commands(workflow_path, job_id)
    for fragment in fragments:
        assert fragment in commands, f"{hook_id} lost whole-tree fragment {fragment!r}"

    assert job.get("continue-on-error") is not True
    for step in job["steps"]:
        assert step.get("continue-on-error") is not True, (
            f"a step of {job_id} ({workflow_path.name}) is continue-on-error, so "
            f"{hook_id}'s whole-tree run can fail silently"
        )
    # `if: always()` on the job itself is not a skip condition (it runs even
    # when its `needs` failed); a job-level `if:` of anything else would be.
    job_if = job.get("if")
    assert job_if in (None, "always()"), (
        f"{job_id} acquired a conditional if: {job_if!r}"
    )


@pytest.mark.parametrize(("hook_id", "backstop"), BACKSTOPS.items())
def test_backstop_job_is_required(
    hook_id: str, backstop: tuple[Path, str, tuple[str, ...]]
) -> None:
    _workflow_path, job_id, _fragments = backstop
    job_name = str(_job(*backstop[:2]).get("name", job_id))
    if job_id in EXTERNAL_REQUIRED_JOBS:
        assert (
            job_id in EXPECTED_EXTERNAL_CONTEXTS
            or job_name in EXPECTED_EXTERNAL_CONTEXTS
        ), (
            f"{hook_id}'s backstop job {job_id!r} is not asserted by CI Summary's "
            "Layer-4 EXPECTED_EXTERNAL_CONTEXTS"
        )
    else:
        # CI Summary matches a job by its display name; a job whose id differs
        # from its name (OMN-21940: release-identity-gate / "Release Identity
        # Gate") is registered under the name.
        assert job_id in STRICT_GATE_JOBS or job_name in STRICT_GATE_JOBS, (
            f"{hook_id}'s backstop job {job_id!r} is not in STRICT_GATE_JOBS"
        )
        assert job_id not in SOFT_ALLOWLIST
        assert job_name not in SOFT_ALLOWLIST


def test_workflows_carry_no_pull_request_paths_filter() -> None:
    for workflow_path in {CI_WORKFLOW, TOPIC_CLOSURE_WORKFLOW}:
        pull_request = _pull_request_trigger(workflow_path)
        assert "paths" not in pull_request, (
            f"{workflow_path.name} gained a paths filter"
        )
        assert "paths-ignore" not in pull_request, (
            f"{workflow_path.name} gained a paths-ignore filter"
        )
