# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC3 of OMN-22949: no workflow of this public repository names a self-hosted or omnibase- label on a job that runs for a pull request or a merge."""

from __future__ import annotations

from pathlib import Path

import yaml

from omnimarket.nodes.node_workflow_routing_scan_compute.handlers import (
    HandlerWorkflowRoutingScan,
)
from omnimarket.nodes.node_workflow_routing_scan_compute.models import (
    ModelScannedRepository,
    ModelWorkflowFile,
    ModelWorkflowRoutingScanRequest,
)
from tests.nodes.node_workflow_routing_scan_compute.support import (
    job_workflow,
    policy,
)

_HANDLER = HandlerWorkflowRoutingScan()
_WORKFLOWS = Path(__file__).resolve().parents[3] / ".github" / "workflows"
_FLEET = ("self-hosted", "omnibase-ci")
_TRIGGERS = frozenset({"pull_request", "pull_request_target", "merge_group"})
_CALLEE = "runtime-rebuild-trigger-reusable.yml"
# The called workflow of the rebuild trigger carries the fleet labels in its own runs-on fallback.
_CALLEE_SOURCE = job_workflow("[self-hosted, omnibase-ci, arch-amd64]").replace(
    "on: [push]", "on: [workflow_call]"
)


def _runs_for_change(source: str) -> bool:
    parsed = yaml.safe_load(source)
    on = parsed.get(True, parsed.get("on")) if isinstance(parsed, dict) else None
    names = set(on) if isinstance(on, (dict, list, str)) else set()
    return bool(names & _TRIGGERS) if not isinstance(on, str) else on in _TRIGGERS


def _errors(extra: tuple[tuple[str, str], ...] = (), tree: bool = True) -> set[str]:
    own = tuple(
        ModelWorkflowFile(
            path=f".github/workflows/{path.name}", source=path.read_text("utf-8")
        )
        for path in sorted(_WORKFLOWS.glob("*.y*ml") if tree else ())
    ) + tuple(
        ModelWorkflowFile(path=f".github/workflows/{name}", source=source)
        for name, source in extra
    )
    callee = ModelWorkflowFile(
        path=f".github/workflows/{_CALLEE}", source=_CALLEE_SOURCE
    )
    result = _HANDLER.handle(
        ModelWorkflowRoutingScanRequest(
            policy=policy(),
            expected_repositories=("omnimarket", "omnibase_infra"),
            repositories=(
                ModelScannedRepository(
                    name="omnimarket", visibility="public", workflows=own
                ),
                ModelScannedRepository(
                    name="omnibase_infra", visibility="public", workflows=(callee,)
                ),
            ),
            group7_labels=_FLEET,
        )
    )
    triggered = {w.path.rsplit("/", 1)[-1] for w in own if _runs_for_change(w.source)}
    return {
        n.workflow.rsplit("/", 1)[-1]
        for n in result.group7_public
        if n.repository == "omnimarket" and n.workflow.rsplit("/", 1)[-1] in triggered
    }


def test_public_repo_no_self_hosted_real_tree_reads_zero() -> None:
    assert _errors() == set()


def test_public_repo_no_self_hosted_planted_pull_request_job_is_reported() -> None:
    planted = job_workflow("[self-hosted, omnibase-ci]").replace(
        "on: [push]", "on: [pull_request]"
    )

    assert _errors((("planted.yml", planted),), tree=False) == {"planted.yml"}


def test_public_repo_no_self_hosted_planted_caller_of_the_fleet_callee_is_reported() -> (
    None
):
    caller = (
        "name: c\non:\n  pull_request:\n    types: [closed]\njobs:\n  call:\n"
        f"    uses: OmniNode-ai/omnibase_infra/.github/workflows/{_CALLEE}@dev\n"
    )

    assert _errors((("planted-caller.yml", caller),), tree=False) == {
        "planted-caller.yml"
    }


def test_public_repo_no_self_hosted_a_scheduled_job_is_not_reported() -> None:
    nightly = job_workflow("[self-hosted, omnibase-ci]").replace(
        "on: [push]", "on:\n  schedule:\n    - cron: '0 1 * * *'"
    )

    assert _errors((("nightly.yml", nightly),), tree=False) == set()
