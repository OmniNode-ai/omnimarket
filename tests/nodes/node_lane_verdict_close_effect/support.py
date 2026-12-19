# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Fakes and ledger lines of the lane verdict close tests."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast

from omnibase_core.container import ModelONEXContainer

from omnimarket.nodes.node_lane_verdict_close_effect.models import (
    ModelLaneVerdictCloseCommand,
    ModelPrLive,
    ProtocolPrLiveRead,
    ProtocolPrWrites,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ProtocolLedgerRowSource,
    ProtocolReadingAppender,
)

NOW = datetime(2026, 12, 19, 1, 0, tzinfo=UTC)
SINCE = datetime(2026, 12, 18, 0, 0, tzinfo=UTC)
SHA_A = "a" * 40
SHA_B = "b" * 40


def claim(lane: str, pr: str, stamp: str = "2026-12-18T20:00:00Z") -> str:
    return f"{stamp} | CLAIM | lane={lane} | ticket=OMN-1 | pr={pr} | text"


def terminal(
    lane: str,
    superseded_by: str,
    head: str,
    stamp: str = "2026-12-18T21:00:00Z",
    outcome: str = "superseded",
) -> str:
    return (
        f"{stamp} | TERMINAL | lane={lane} | ticket=OMN-1 | outcome={outcome}"
        f" | superseded-by={superseded_by} | head={head} | text"
    )


class FakePrs:
    def __init__(self, live: dict[str, ModelPrLive | None]) -> None:
        self.live = live
        self.reads: list[str] = []

    def read(self, key: str) -> ModelPrLive | None:
        self.reads.append(key)
        return self.live.get(key)


class FakeWrites:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def claim(self, key: str) -> None:
        self.calls.append(("claim", key))

    def comment(self, key: str, body: str) -> None:
        self.calls.append(("comment", key + "|" + body))

    def close(self, key: str) -> None:
        self.calls.append(("close", key))

    def kinds(self) -> list[str]:
        return [kind for kind, _ in self.calls]


def open_pr(head: str, *, diff: bool = True) -> ModelPrLive:
    n = 5 if diff else 0
    return ModelPrLive(
        state="OPEN", head=head, additions=n, deletions=n, changed_files=n
    )


def merged() -> ModelPrLive:
    return ModelPrLive(
        state="MERGED", head=SHA_B, additions=1, deletions=1, changed_files=1
    )


def ledger(*lines: str) -> InMemoryLedger:
    return InMemoryLedger(list(lines))


class StubContainer:
    """The one container call the handler makes: an optional service lookup by protocol."""

    def __init__(self, services: dict[type, object]) -> None:
        self._services = services

    def get_service_optional(self, protocol: type) -> object | None:
        return self._services.get(protocol)


def container_of(
    led: InMemoryLedger, prs: FakePrs, writes: FakeWrites
) -> ModelONEXContainer:
    return cast(
        "ModelONEXContainer",
        StubContainer(
            {
                ProtocolLedgerRowSource: led,
                ProtocolReadingAppender: led,
                ProtocolPrLiveRead: prs,
                ProtocolPrWrites: writes,
            }
        ),
    )


def command(correlation_id: str = "c-1") -> ModelLaneVerdictCloseCommand:
    return ModelLaneVerdictCloseCommand(
        correlation_id=correlation_id, since=SINCE, now=NOW, lane="lane-verdict-close"
    )
