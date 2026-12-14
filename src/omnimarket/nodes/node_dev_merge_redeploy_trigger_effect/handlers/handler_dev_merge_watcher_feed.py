# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerDevMergeWatcherFeed -- the lab publishes what the PR watcher read (OMN-27597).

Canonical def-B handler: ``handle(request) -> result``. The PR watcher's state holds every merge
it has read (its ``merges`` map). For each one this handler publishes the pr-merged event, whose
id is the deterministic ``pr_merged_event_id`` of the repository, pull request and merge sha, and
hands a merge of a configured repository to ``DevMergeRedeployHost.accept_merged``, which is the
node's one path to a build request. It replaces the two Actions workflows a public repository can
no longer run on a lab machine, and writes no producer of its own.

What was published is recorded in ``sent_path`` after the bus took it, so a restart repeats none
and a refused write is retried on the next read.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from pydantic import ValidationError

from omnimarket.delegated_test_loop.lab_run_bus import (
    ProtocolLabRunBus,
    event_type_for,
)
from omnimarket.events.github import pr_merged_event_id
from omnimarket.lab_work.bus import _bytes
from omnimarket.models.dev_merge_redeploy import ModelDevMergeRedeployTopics
from omnimarket.models.dev_merge_redeploy_overlay import ModelDevMergeRedeployPolicy
from omnimarket.models.model_repo_merged import ALLOWED_OWNER, ModelRepoMerged
from omnimarket.nodes.node_dev_merge_redeploy_trigger_effect.handlers.adapter_dev_merge_redeploy_host import (
    DevMergeRedeployHost,
)
from omnimarket.nodes.node_dev_merge_redeploy_trigger_effect.handlers.handler_dev_merge_redeploy_trigger import (
    correlation_id_for,
)
from omnimarket.nodes.node_dev_merge_redeploy_trigger_effect.models.model_dev_merge_watcher_feed import (
    ModelWatcherMergeFeedRequest,
    ModelWatcherMergeFeedResult,
)

logger = logging.getLogger(__name__)
SOURCE = "lab-watcher-feed"
_TICKET = re.compile(r"OMN-\d+")


def _read_sent(path: Path) -> dict[str, set[str]]:
    if not path.is_file():
        return {"pr_merged": set(), "requested": set()}
    raw = json.loads(path.read_text())
    return {k: set(raw.get(k, [])) for k in ("pr_merged", "requested")}


def _write_sent(path: Path, sent: dict[str, set[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = path.with_name(path.name + ".tmp")
    scratch.write_text(json.dumps({k: sorted(v) for k, v in sent.items()}))
    os.replace(scratch, path)


class HandlerDevMergeWatcherFeed:
    """Publish the pr-merged event and start the build request for each merge the watcher read."""

    def __init__(
        self,
        policy: ModelDevMergeRedeployPolicy,
        *,
        host: DevMergeRedeployHost,
        bus: ProtocolLabRunBus,
        topics: ModelDevMergeRedeployTopics,
        sent_path: Path,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._policy = policy
        self._host = host
        self._bus = bus
        self._topics = topics
        self._sent_path = sent_path
        self._clock = clock

    async def handle(
        self, request: ModelWatcherMergeFeedRequest
    ) -> ModelWatcherMergeFeedResult:
        state = json.loads(request.state_path.read_text())
        merges = state.get("merges", {})
        rows = sorted(
            (m for m in merges.values() if isinstance(m, dict)),
            key=lambda m: str(m.get("merged_at", "")),
        )
        sent = _read_sent(self._sent_path)
        published = requested = already = unreadable = 0
        for row in rows:
            try:
                event = ModelRepoMerged(
                    repo=f"{ALLOWED_OWNER}/{row['repo']}",
                    base=row["base"],
                    merge_sha=row["merge_sha"],
                    pr_number=row["number"],
                    merged_at=row["merged_at"],
                    source=SOURCE,
                )
            except (KeyError, ValidationError):
                unreadable += 1
                continue
            event_id = str(
                pr_merged_event_id(event.repo, event.pr_number, event.merge_sha)
            )
            if event_id in sent["pr_merged"]:
                already += 1
            elif await self._publish_pr_merged(event, row, event_id):
                sent["pr_merged"].add(event_id)
                _write_sent(self._sent_path, sent)
                published += 1
            cid = str(correlation_id_for(event.repo, event.merge_sha))
            repo = self._policy.for_repo(event.repo)
            if (
                repo is not None
                and event.base in repo.base_branches
                and cid not in sent["requested"]
            ):
                await self._host.accept_merged(event)
                sent["requested"].add(cid)
                _write_sent(self._sent_path, sent)
                requested += 1
        return ModelWatcherMergeFeedResult(
            read=len(rows),
            pr_merged_published=published,
            build_requested=requested,
            already_sent=already,
            unreadable=unreadable,
        )

    async def _publish_pr_merged(
        self, event: ModelRepoMerged, row: dict[str, Any], event_id: str
    ) -> bool:
        head_ref = str(row.get("head_ref") or "")
        found = _TICKET.search(str(row.get("title", ""))) or _TICKET.search(head_ref)
        payload = {
            "event_id": event_id,
            "topic": self._topics.pr_merged,
            "repo": event.repo,
            "branch": head_ref or event.base,
            "pr_number": event.pr_number,
            "ticket": found.group(0) if found else "",
            "merged_at": event.merged_at.isoformat(),
            "published_at": self._clock().isoformat(),
        }
        envelope = ModelEventEnvelope[dict[str, object]](
            payload=payload, event_type=event_type_for(self._topics.pr_merged)
        )
        try:
            await self._bus.publish(
                self._topics.pr_merged, event_id.encode("utf-8"), _bytes(envelope)
            )
        except Exception as exc:
            logger.warning(
                "watcher feed: pr-merged for %s#%d not published: %s: %s",
                event.repo,
                event.pr_number,
                type(exc).__name__,
                exc,
            )
            return False
        return True


__all__ = ["SOURCE", "HandlerDevMergeWatcherFeed"]
