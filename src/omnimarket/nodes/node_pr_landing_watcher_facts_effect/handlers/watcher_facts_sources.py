# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""File-backend ports of the landing watcher facts node (OMN-23507).

- WatcherStateFile: the PR watcher's state file, read once per pass.
- JsonlEventJournalPublisher: appends each written or failed event, with its topic, to a journal.
- JournalAndBusGoalPublisher: the journal, and each goal judgment sent on the bus too (OMN-20866).

The overlay names every path; build_watcher_facts_ports, in the node's handler file, wires them.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from pydantic import BaseModel

from omnimarket.handlers.bus_lane_event_publisher import BusLaneEventPublisher
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.handlers.watcher_facts_errors import (
    WatcherFactsSourceError,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.models.model_watcher_facts_overlay import (
    EnumGoalJudgedPublisher,
    ModelWatcherFactsOverlay,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.protocols.protocol_watcher_facts import (
    ProtocolWatcherFactsPublisher,
)

EVENT_JOURNAL_NAME = "watcher-facts-events.jsonl"


class WatcherStateFile:
    """The PR watcher's state file."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def read_state(self) -> object:
        try:
            return json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise WatcherFactsSourceError(
                f"{self._path} unreadable: {type(exc).__name__}"
            ) from None


class JsonlEventJournalPublisher:
    """Appends each event, with its topic, to a journal."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def publish(self, topic: str, event: BaseModel) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8") as fh:
            fh.write(
                json.dumps({"topic": topic, "event": event.model_dump(mode="json")})
                + "\n"
            )


class JournalAndBusGoalPublisher:
    """Journals every event, and sends each goal judgment with its acknowledgement."""

    def __init__(
        self,
        journal: ProtocolWatcherFactsPublisher,
        bus: ProtocolWatcherFactsPublisher,
        goal_topic: str,
    ) -> None:
        self._journal = journal
        self._bus = bus
        self._goal_topic = goal_topic

    def publish(self, topic: str, event: BaseModel) -> None:
        self._journal.publish(topic, event)
        if topic == self._goal_topic:
            self._bus.publish(topic, event)


def _publisher_refusal(overlay: ModelWatcherFactsOverlay) -> str | None:
    """Why the publisher setting cannot be followed, naming the key; None when it can.

    There is no fallback: a setting that cannot be followed publishes nothing.
    """
    kind, topic = overlay.goal_judged_publisher, overlay.goal_judged_topic
    if kind is None:
        return (
            None
            if topic is None
            else "goal_judged_publisher is required when goal_judged_topic is set"
        )
    if kind is EnumGoalJudgedPublisher.JOURNAL:
        return None
    if topic is None:
        return "goal_judged_topic is required when goal_judged_publisher is bus"
    if bool(overlay.bus_lane) == bool(overlay.bootstrap_servers):
        return (
            "goal_judged_publisher bus needs exactly one of bus_lane, bootstrap_servers"
        )
    if overlay.bus_lane and not overlay.workspace_root:
        return "workspace_root is required when bus_lane is set"
    return None


def build_publisher(
    overlay: ModelWatcherFactsOverlay, journal: JsonlEventJournalPublisher
) -> ProtocolWatcherFactsPublisher:
    refusal = _publisher_refusal(overlay)
    if refusal is not None:
        raise ValueError(refusal)
    if (
        overlay.goal_judged_publisher is not EnumGoalJudgedPublisher.BUS
        or overlay.goal_judged_topic is None
    ):
        return journal
    return JournalAndBusGoalPublisher(
        journal,
        BusLaneEventPublisher(
            bus_lane=overlay.bus_lane,
            workspace_root=None
            if overlay.workspace_root is None
            else str(resolve_path(overlay.workspace_root)),
            bootstrap_servers=overlay.bootstrap_servers,
        ),
        overlay.goal_judged_topic,
    )


def resolve_path(value: str) -> Path:
    return Path(os.path.expanduser(os.path.expandvars(value)))


__all__: list[str] = [
    "EVENT_JOURNAL_NAME",
    "JournalAndBusGoalPublisher",
    "JsonlEventJournalPublisher",
    "WatcherStateFile",
    "build_publisher",
    "resolve_path",
]
