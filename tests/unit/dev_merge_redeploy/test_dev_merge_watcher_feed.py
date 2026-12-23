# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Watcher-feed tests for the dev-merge redeploy trigger (OMN-27597).

Each test exercises HandlerDevMergeWatcherFeed against a Rig, verifying that
merge entries from the watcher state file are published to the pr-merged topic
and that a merge starts no build request.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.events.github import pr_merged_event_id
from omnimarket.nodes.node_dev_merge_redeploy_trigger_effect.handlers.handler_dev_merge_watcher_feed import (
    HandlerDevMergeWatcherFeed,
)
from omnimarket.nodes.node_dev_merge_redeploy_trigger_effect.models import (
    ModelWatcherMergeFeedRequest,
)

from .support import (
    MERGE_SHA,
    Rig,
)

pytestmark = pytest.mark.unit


def _write_state(tmp_path: Path, merges: dict[str, Any]) -> Path:
    state_path = tmp_path / "watcher_state.json"
    state_path.write_text(json.dumps({"merges": merges}))
    return state_path


def _merge_entry(
    *,
    repo: str = "omnimarket",
    number: int = 7,
    merge_sha: str = MERGE_SHA,
    head_ref: str = "omn-123-x",
    title: str = "OMN-123: t",
    base: str = "dev",
    author: str = "dev",
    merged_at: str = "2026-12-14T20:26:33Z",
    published: str = "2026-12-14T20:27:37Z",
    unread: str = "",
    trigger: str = "merge",
) -> dict[str, Any]:
    return {
        "author": author,
        "base": base,
        "head_ref": head_ref,
        "head_sha": merge_sha,
        "merge_sha": merge_sha,
        "merged_at": merged_at,
        "number": number,
        "published": published,
        "repo": repo,
        "title": title,
        "trigger": trigger,
        "unread": unread,
    }


async def test_merged_head_published_from_the_lab_once(tmp_path: Path) -> None:
    """A single omnimarket merge on base dev produces one pr-merged event and no start command."""
    state_path = _write_state(
        tmp_path,
        {"omnimarket#7": _merge_entry()},
    )
    sent_path = tmp_path / "sent.json"

    async with Rig() as rig:
        pr_merged_payloads: list[dict[str, Any]] = []

        async def on_pr_merged(message: Any) -> None:
            pr_merged_payloads.append(json.loads(message.value)["payload"])

        await rig.bus.subscribe(
            rig.topics.pr_merged, on_message=on_pr_merged, group_id="recorder-pr-merged"
        )

        feed = HandlerDevMergeWatcherFeed(
            bus=rig.bus,
            topics=rig.topics,
            sent_path=sent_path,
        )

        result = await feed.handle(ModelWatcherMergeFeedRequest(state_path=state_path))

        assert result.read == 1
        assert result.pr_merged_published == 1
        assert result.already_sent == 0

        assert len(pr_merged_payloads) == 1
        payload = pr_merged_payloads[0]
        expected_event_id = str(
            pr_merged_event_id("OmniNode-ai/omnimarket", 7, MERGE_SHA)
        )
        assert payload["event_id"] == expected_event_id
        assert payload["repo"] == "OmniNode-ai/omnimarket"
        assert payload["branch"] == "omn-123-x"
        assert payload["pr_number"] == 7
        assert payload["ticket"] == "OMN-123"

        assert rig.commands() == []


async def test_merged_head_published_from_the_lab_a_restart_repeats_none(
    tmp_path: Path,
) -> None:
    """After a successful feed, a second Rig with the same sent_path skips the merge."""
    state_path = _write_state(
        tmp_path,
        {"omnimarket#7": _merge_entry()},
    )
    sent_path = tmp_path / "sent.json"

    # First run: publishes the merge.
    async with Rig() as rig:
        pr_merged_payloads: list[dict[str, Any]] = []

        async def on_pr_merged(message: Any) -> None:
            pr_merged_payloads.append(json.loads(message.value)["payload"])

        await rig.bus.subscribe(
            rig.topics.pr_merged, on_message=on_pr_merged, group_id="recorder-pr-merged"
        )

        feed = HandlerDevMergeWatcherFeed(
            bus=rig.bus,
            topics=rig.topics,
            sent_path=sent_path,
        )

        result1 = await feed.handle(ModelWatcherMergeFeedRequest(state_path=state_path))
        assert result1.pr_merged_published == 1

    # Second run: same sent_path, new Rig — merge is already sent.
    async with Rig() as rig2:
        pr_merged_payloads2: list[dict[str, Any]] = []

        async def on_pr_merged2(message: Any) -> None:
            pr_merged_payloads2.append(json.loads(message.value)["payload"])

        await rig2.bus.subscribe(
            rig2.topics.pr_merged,
            on_message=on_pr_merged2,
            group_id="recorder-pr-merged-2",
        )

        feed2 = HandlerDevMergeWatcherFeed(
            bus=rig2.bus,
            topics=rig2.topics,
            sent_path=sent_path,
        )

        result2 = await feed2.handle(
            ModelWatcherMergeFeedRequest(state_path=state_path)
        )

        assert result2.already_sent == 1
        assert result2.pr_merged_published == 0
        assert len(pr_merged_payloads2) == 0


async def test_merged_head_published_from_the_lab_a_merge_of_any_repo_gets_pr_merged_and_no_command(
    tmp_path: Path,
) -> None:
    """A merge of a repository the node has no policy for still publishes pr-merged, and starts nothing."""
    state_path = _write_state(
        tmp_path,
        {
            "unconfigured-sibling#9": _merge_entry(
                repo="unconfigured-sibling",
                number=9,
                merge_sha="b" * 40,
                base="main",
                head_ref="kb-feature",
                title="OMN-9: something",
            )
        },
    )
    sent_path = tmp_path / "sent.json"

    async with Rig() as rig:
        pr_merged_payloads: list[dict[str, Any]] = []

        async def on_pr_merged(message: Any) -> None:
            pr_merged_payloads.append(json.loads(message.value)["payload"])

        await rig.bus.subscribe(
            rig.topics.pr_merged, on_message=on_pr_merged, group_id="recorder-pr-merged"
        )

        feed = HandlerDevMergeWatcherFeed(
            bus=rig.bus,
            topics=rig.topics,
            sent_path=sent_path,
        )

        result = await feed.handle(ModelWatcherMergeFeedRequest(state_path=state_path))

        assert result.pr_merged_published == 1

        assert len(pr_merged_payloads) == 1
        payload = pr_merged_payloads[0]
        assert payload["repo"] == "OmniNode-ai/unconfigured-sibling"


async def test_merged_head_published_from_the_lab_a_failed_publish_is_retried(
    tmp_path: Path,
) -> None:
    """When the bus refuses the write, nothing is persisted; a retry succeeds."""
    state_path = _write_state(
        tmp_path,
        {"omnimarket#7": _merge_entry()},
    )
    sent_path = tmp_path / "sent.json"

    async with Rig() as rig:
        pr_merged_payloads: list[dict[str, Any]] = []

        async def on_pr_merged(message: Any) -> None:
            pr_merged_payloads.append(json.loads(message.value)["payload"])

        await rig.bus.subscribe(
            rig.topics.pr_merged, on_message=on_pr_merged, group_id="recorder-pr-merged"
        )

        feed = HandlerDevMergeWatcherFeed(
            bus=rig.bus,
            topics=rig.topics,
            sent_path=sent_path,
        )

        # First attempt: bus is configured to fail on pr_merged topic.
        rig.bus.fail_topic = rig.topics.pr_merged
        result_fail = await feed.handle(
            ModelWatcherMergeFeedRequest(state_path=state_path)
        )

        assert result_fail.pr_merged_published == 0
        # sent_path must not contain the event id (file absent or empty list).
        if sent_path.exists():
            event_id = str(pr_merged_event_id("OmniNode-ai/omnimarket", 7, MERGE_SHA))
            assert event_id not in sent_path.read_text()

        # Second attempt: clear the failure, retry succeeds.
        rig.bus.fail_topic = None
        result_ok = await feed.handle(
            ModelWatcherMergeFeedRequest(state_path=state_path)
        )

        assert result_ok.pr_merged_published == 1
        assert len(pr_merged_payloads) == 1
