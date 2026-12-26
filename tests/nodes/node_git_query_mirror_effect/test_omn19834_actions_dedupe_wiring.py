# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A merge the Actions producer published is not published by the mirror (OMN-19834 AC3).

The runtime builds the node with no injected lookup, so the only way it can know
what another producer published is to consume ``onex.evt.github.pr-merged.v1``.
These tests drive that payload through the runtime's own auto-wiring.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.models.github.model_pr_merged_event import ModelPRMergedEvent
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from omnibase_infra.runtime.auto_wiring.handler_wiring import wire_from_manifest
from omnibase_infra.runtime.auto_wiring.models import ModelAutoWiringManifest
from omnibase_infra.runtime.message_dispatch_engine import MessageDispatchEngine

from omnimarket.events.topics import PR_MERGED_TOPIC_V1
from omnimarket.nodes.node_git_query_mirror_effect.git_mirror import GitQueryMirror
from omnimarket.nodes.node_git_query_mirror_effect.models.model_git_query_mirror import (
    EnumGitQueryOperation,
    ModelGitQueryRequest,
)
from tests.nodes.node_git_query_mirror_effect.test_omn19834_mirror_merge_events import (
    CONTRACT,
    REPO,
    TripwireGh,
    Upstream,
    make_mirror,
)

pytestmark = pytest.mark.unit


def actions_payload(repo: str, pr_number: int, merge_sha: str) -> dict[str, object]:
    """The payload the Actions publisher builds, through its own model."""
    event = ModelPRMergedEvent(
        repo=repo,
        pr_number=pr_number,
        base_ref="dev",
        head_ref=f"omn-{pr_number}-x",
        merge_sha=merge_sha,
        author="someone",
        changed_files=[],
        ticket_ids=[],
        title=f"work (#{pr_number})",
    )
    return event.model_dump(mode="json")


async def dispatch(topic: str, event_type: str, payload: dict[str, object]) -> str:
    """Deliver one message to the node as the runtime wires it; return the result."""
    manifest = discover_contracts_from_paths([CONTRACT])
    assert not manifest.errors, manifest.errors
    bus = EventBusInmemory(environment="mirror-dedupe", group="mirror-dedupe")
    await bus.start()
    engine = MessageDispatchEngine()
    try:
        report = await wire_from_manifest(
            ModelAutoWiringManifest(contracts=tuple(manifest.contracts)),
            engine,
            event_bus=bus,
            environment="local",
        )
        assert report.total_failed == 0
        engine.freeze()
        envelope: ModelEventEnvelope[object] = ModelEventEnvelope(
            payload=payload, event_type=event_type
        )
        result = await engine.dispatch(topic, envelope)
    finally:
        await bus.close()
    assert result.error_message is None, result.error_message
    return str(result.output_events)


async def dispatch_pr_merged(payload: dict[str, object]) -> None:
    await dispatch(PR_MERGED_TOPIC_V1, "github.pr-merged", payload)


@pytest.fixture
def mirrored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Upstream, GitQueryMirror]:
    monkeypatch.setenv("ONEX_GIT_QUERY_MIRROR_ROOT", str(tmp_path / "mirrors"))
    upstream = Upstream(tmp_path)
    upstream.open_pr(20, "omn-20-actions", "a20.txt")
    upstream.open_pr(21, "omn-21-mirror", "a21.txt")
    mirror = make_mirror(tmp_path, upstream, gh=TripwireGh())
    assert mirror.sync(REPO).ok
    return upstream, mirror


def test_consumed_actions_event_stops_the_mirror_publishing_it(
    mirrored: tuple[Upstream, GitQueryMirror],
) -> None:
    upstream, mirror = mirrored
    sha = upstream.squash_merge("omn-20-actions", "actions saw it (#20)")
    upstream.squash_merge("omn-21-mirror", "only the mirror saw it (#21)")
    asyncio.run(dispatch_pr_merged(actions_payload(REPO, 20, sha)))
    result = mirror.sync(REPO)
    assert result.merged_prs is not None
    assert [e.pr_number for e in result.merged_prs] == [21]


def test_actions_event_drops_a_merge_already_queued_and_unacknowledged(
    mirrored: tuple[Upstream, GitQueryMirror],
) -> None:
    upstream, mirror = mirrored
    sha = upstream.squash_merge("omn-20-actions", "queued first (#20)")
    assert [e.pr_number for e in mirror.sync(REPO).merged_prs or []] == [20]
    asyncio.run(dispatch_pr_merged(actions_payload(REPO, 20, sha)))
    assert mirror.pending_merges(REPO) == []
    assert not list((mirror.mirror_path(REPO) / "onex_merge_outbox").glob("*.json"))


def test_event_for_an_unmirrored_repository_leaves_no_mirror_directory(
    mirrored: tuple[Upstream, GitQueryMirror],
) -> None:
    _, mirror = mirrored
    other = "OmniNode-ai/elsewhere"
    asyncio.run(dispatch_pr_merged(actions_payload(other, 20, "abcdef1234")))
    assert not mirror.mirror_path(other).exists()


def test_sync_command_still_reaches_the_query_handler(
    mirrored: tuple[Upstream, GitQueryMirror],
) -> None:
    command = ModelGitQueryRequest(operation=EnumGitQueryOperation.STATUS, repo=REPO)
    output = asyncio.run(
        dispatch(
            "onex.cmd.omnimarket.git-query-mirror-requested.v1",
            "omnimarket.git-query-mirror-requested",
            command.model_dump(mode="json"),
        )
    )
    assert "ModelGitQueryResponse" in output or str(command.correlation_id) in output
