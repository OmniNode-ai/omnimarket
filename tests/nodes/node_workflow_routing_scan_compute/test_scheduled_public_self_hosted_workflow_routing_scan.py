# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC4 of OMN-22949: no scheduled workflow of this public repository resolves its runner to a self-hosted label."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_workflow_routing_scan_compute.handlers import (
    HandlerWorkflowRoutingScan,
)
from omnimarket.nodes.node_workflow_routing_scan_compute.models import (
    ModelRepositoryVariable,
    ModelScannedRepository,
    ModelWorkflowFile,
    ModelWorkflowRoutingScanRequest,
    ModelWorkflowRoutingScanResult,
)
from tests.nodes.node_workflow_routing_scan_compute.support import (
    job_workflow,
    policy,
)

_WORKFLOWS = Path(__file__).resolve().parents[3] / ".github" / "workflows"

# The values the variables hold for this repository, as omnibase_infra commits
# them (config/runner_routing_policy.yaml, probe_placement_variables.omnimarket)
# and the probe-placement-drift workflow keeps true against the live ones.
_COMMITTED = {
    "OMNI_PUBLIC_PR_RUNS_ON_JSON": '["ubuntu-latest"]',
    "OMNI_TRUSTED_CI_RUNS_ON_JSON": '["ubuntu-latest"]',
    "OMNI_SECURITY_SCAN_RUNS_ON_JSON": '["ubuntu-latest"]',
    "OMNI_DOCKER_CI_RUNS_ON_JSON": '["ubuntu-latest"]',
    "OMNI_REQUIRED_CI_RUNS_ON_JSON": '["ubuntu-latest"]',
}

_HOSTED = "ubuntu-latest"
_SEAM = (
    '"${{ fromJSON(vars.OMNI_TRUSTED_CI_RUNS_ON_JSON || \'[\\"ubuntu-latest\\"]\') }}"'
)
_FORK_SEAM = (
    "\"${{ (github.event_name == 'pull_request' && "
    "github.event.pull_request.head.repo.full_name != github.repository) "
    "&& fromJSON(vars.OMNI_PUBLIC_PR_RUNS_ON_JSON || '[\\\"ubuntu-latest\\\"]') "
    '|| fromJSON(vars.OMNI_TRUSTED_CI_RUNS_ON_JSON || \'[\\"ubuntu-latest\\"]\') }}"'
)

# Every reusable workflow of another repository that a scheduled workflow here
# calls, keyed by the exact `uses:` text, with the runs-on its job has at that
# ref. A pin change misses the key, which reads as an unread callee and fails.
_CALLEES = {
    "OmniNode-ai/omnibase_infra/.github/workflows/delegation-health-reusable.yml"
    "@dev-20261118210333-41821105a4a7": _SEAM,
    "OmniNode-ai/omnibase_infra/.github/workflows/probe-placement-drift-reusable.yml"
    "@dev-20261222121632-8baa55d58e48": _HOSTED,
    "OmniNode-ai/omniclaude/.github/workflows/required-check-skip-guard-reusable.yml"
    "@dev-20261023162355-3e657bae8f91": _FORK_SEAM,
}


def _scheduled(source: str) -> str:
    return source.replace("on: [push]", "on:\n  schedule:\n    - cron: '0 1 * * *'")


def _callees(own: tuple[ModelWorkflowFile, ...]) -> list[ModelScannedRepository]:
    used: set[str] = set()
    for file in own:
        for job in (yaml.safe_load(file.source).get("jobs") or {}).values():
            if job.get("uses") in _CALLEES:
                used.add(job["uses"])
    files: dict[str, list[ModelWorkflowFile]] = {}
    for uses in sorted(used):
        _, repo, rest = uses.split("/", 2)
        files.setdefault(repo, []).append(
            ModelWorkflowFile(
                path=rest.split("@")[0],
                source=job_workflow(_CALLEES[uses]).replace(
                    "on: [push]", "on: [workflow_call]"
                ),
            )
        )
    return [
        ModelScannedRepository(name=name, visibility="public", workflows=tuple(found))
        for name, found in files.items()
    ]


def _scan(
    own: tuple[ModelWorkflowFile, ...],
    variables: dict[str, str] | None = None,
    visibility: str = "public",
) -> ModelWorkflowRoutingScanResult:
    held = _COMMITTED if variables is None else variables
    return HandlerWorkflowRoutingScan().handle(
        ModelWorkflowRoutingScanRequest(
            policy=policy(),
            expected_repositories=("omnimarket",),
            repositories=(
                ModelScannedRepository(
                    name="omnimarket", visibility=visibility, workflows=own
                ),
                *_callees(own),
            ),
            variables=tuple(
                ModelRepositoryVariable(repository="omnimarket", name=name, value=value)
                for name, value in held.items()
            ),
        )
    )


def _planted(source: str) -> tuple[ModelWorkflowFile, ...]:
    return (ModelWorkflowFile(path=".github/workflows/planted.yml", source=source),)


def _refused(result: ModelWorkflowRoutingScanResult) -> set[str]:
    return {
        hit.workflow.rsplit("/", 1)[-1]
        for hit in result.scheduled_public_self_hosted
        if hit.repository == "omnimarket"
    }


def test_scheduled_public_self_hosted_real_tree_reads_zero() -> None:
    own = tuple(
        ModelWorkflowFile(
            path=f".github/workflows/{path.name}", source=path.read_text("utf-8")
        )
        for path in sorted(_WORKFLOWS.glob("*.y*ml"))
    )

    assert _refused(_scan(own)) == set()


@pytest.mark.parametrize(
    "runs_on",
    [
        "[self-hosted, omnibase-ci, arch-amd64]",
        "{group: lab}",
        '"${{ fromJSON(vars.OMNI_TRUSTED_CI_RUNS_ON_JSON || \'[\\"self-hosted\\"]\') }}"',
        "${{ vars.SOME_OTHER_VARIABLE }}",
        "${{ needs.route.outputs.labels }}",
    ],
)
def test_scheduled_public_self_hosted_planted_job_is_refused(runs_on: str) -> None:
    result = _scan(_planted(_scheduled(job_workflow(runs_on))))

    assert _refused(result) == {"planted.yml"}


@pytest.mark.parametrize(
    "variables",
    [{"OMNI_TRUSTED_CI_RUNS_ON_JSON": '["self-hosted","omnibase-ci"]'}, {}],
    ids=["variable-holds-self-hosted", "variable-unread"],
)
def test_scheduled_public_self_hosted_variable_is_judged_by_its_value(
    variables: dict[str, str],
) -> None:
    result = _scan(_planted(_scheduled(job_workflow(_SEAM))), variables)

    assert _refused(result) == {"planted.yml"}


def test_scheduled_public_self_hosted_callee_reads_the_callers_variable() -> None:
    uses = next(key for key in _CALLEES if "delegation-health" in key)
    caller = (
        "name: c\non:\n  schedule:\n    - cron: '0 1 * * *'\njobs:\n  call:\n"
        f"    uses: {uses}\n"
    )
    lab = {"OMNI_TRUSTED_CI_RUNS_ON_JSON": '["self-hosted","omnibase-ci"]'}

    assert _refused(_scan(_planted(caller))) == set()
    assert _refused(_scan(_planted(caller), lab)) == {"planted.yml"}


def test_scheduled_public_self_hosted_caller_of_an_unread_callee_is_refused() -> None:
    caller = (
        "name: c\non:\n  schedule:\n    - cron: '0 1 * * *'\njobs:\n  call:\n"
        "    uses: OmniNode-ai/omnibase_infra/.github/workflows/unread.yml@dev\n"
    )

    assert _refused(_scan(_planted(caller))) == {"planted.yml"}


def test_scheduled_public_self_hosted_controls_are_not_refused() -> None:
    lab = job_workflow("[self-hosted, omnibase-ci]")

    assert _refused(_scan(_planted(_scheduled(job_workflow(_HOSTED))))) == set()
    assert _refused(_scan(_planted(_scheduled(job_workflow(_SEAM))))) == set()
    assert _refused(_scan(_planted(lab))) == set()
    assert _refused(_scan(_planted(_scheduled(lab)), visibility="private")) == set()
