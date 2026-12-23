# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A brief whose repository is frozen is refused unless it moves code out, is a thin shim or is a named emergency fix."""

from pathlib import Path

import pytest

from omnimarket.nodes.node_dispatch_brief_shape_compute.handlers.handler_dispatch_brief_shape import (
    HandlerBriefRepository,
)
from omnimarket.nodes.node_dispatch_brief_shape_compute.models.model_dispatch_brief_shape import (
    ModelBriefDestinationRequest,
    ModelBriefDestinationResult,
)


@pytest.fixture
def policy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    path = tmp_path / "brief_destinations" / "overlay.yaml"
    path.parent.mkdir()
    path.write_text(
        "frozen_repositories: [frozen-repo]\nmigration_repository: omnimarket\n"
    )
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))
    return path


def _check(brief: str, repository: str) -> ModelBriefDestinationResult:
    return HandlerBriefRepository().handle(
        ModelBriefDestinationRequest(authored_prose=brief, repository=repository)
    )


@pytest.mark.parametrize("repository", ["frozen-repo", "some-org/frozen-repo"])
def test_a_plain_fix_brief_is_refused_with_the_destination(
    policy: Path, repository: str
) -> None:
    ((status, reason),) = _check("Fix the failing retry.", repository).refusals
    assert status == "frozen-repository-refused"
    assert "frozen-repo" in reason
    assert "omnimarket" in reason


@pytest.mark.parametrize(
    "line",
    [
        "moves-out=OMN-1",
        "shim-over=node_example_compute",
        "patch-only=OMN-1",
        "- patch-only=OMN-1",
    ],
)
def test_each_declared_exception_is_admitted(policy: Path, line: str) -> None:
    assert _check(f"Do the work.\n{line}\n", "frozen-repo").refusals == ()


@pytest.mark.parametrize(
    "line",
    [
        "patch-only=OMN-<n>",
        "patch-only=",
        "shim-over=example",
        "moves-out=yes",
        "A line may carry patch-only=OMN-1 when it is urgent.",
        "> patch-only=OMN-1",
    ],
)
def test_a_placeholder_or_a_mention_is_not_a_declaration(
    policy: Path, line: str
) -> None:
    assert _check(f"Fix it.\n{line}\n", "frozen-repo").refusals


@pytest.mark.parametrize("repository", ["", "omnimarket"])
def test_other_repositories_are_not_judged(policy: Path, repository: str) -> None:
    assert _check("Fix it.", repository).refusals == ()


def test_an_unread_policy_refuses(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))
    ((status, reason),) = _check("Fix it.", "frozen-repo").refusals
    assert status == "destination-policy-unavailable"
    assert "brief_destinations" in reason


@pytest.mark.asyncio
async def test_the_operation_runs_through_the_runtime_bus(
    policy: Path, tmp_path: Path
) -> None:
    from uuid import uuid4

    from omnimarket.adapters.codex.local_runtime_dispatch import LocalRuntimeDispatch
    from omnimarket.adapters.codex.runtime_client import (
        ModelDispatchBusCommand,
        default_command_topic,
        default_response_topic,
    )

    runtime = LocalRuntimeDispatch(
        adapter_command_topic=default_command_topic(), state_root=tmp_path / "runtime"
    )
    terminal, _evidence = await runtime.dispatch(
        ModelDispatchBusCommand(
            command_name="node_dispatch_brief_shape_compute.check_repository",
            requester="brief-repository-test",
            correlation_id=uuid4(),
            payload=ModelBriefDestinationRequest(
                authored_prose="Fix it.", repository="frozen-repo"
            ).model_dump(mode="json"),
            response_topic=default_response_topic(),
            timeout_seconds=30,
        )
    )
    assert terminal.status == "completed", terminal.error_message
    result = ModelBriefDestinationResult.model_validate(terminal.payload)
    assert result.refusals[0][0] == "frozen-repository-refused"
