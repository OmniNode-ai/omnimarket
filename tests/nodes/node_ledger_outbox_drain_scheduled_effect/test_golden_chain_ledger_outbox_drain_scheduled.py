# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scheduled ledger outbox drain settles parked rows with no later append, single-drain, and bounded."""

from __future__ import annotations

import fcntl
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.models.overlay_documents.model_ledger_outbox_drain_schedule_overlay import (
    ModelLedgerOutboxDrainScheduleOverlay,
)
from omnimarket.nodes.node_ledger_outbox_drain_effect.handlers.handler_outbox_drain import (
    OUTBOX_DRAIN_LOCK_NAME,
    outbox_dir,
    outbox_pending,
)
from omnimarket.nodes.node_ledger_outbox_drain_scheduled_effect.handlers.handler_ledger_outbox_drain_scheduled import (
    HandlerLedgerOutboxDrainScheduled,
)
from tests.nodes.node_ledger_outbox_drain_effect.support import Publisher, queue

pytestmark = pytest.mark.unit
NODE = "node_ledger_outbox_drain_scheduled_effect"
T0 = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)
REQ_A = "aaaaaaaa-2222-4333-8444-555555555555"
REQ_B = "bbbbbbbb-2222-4333-8444-555555555555"
ROW = f"{T0:%Y-%m-%dT%H:%M:%SZ} | TERMINAL | lane=dev | ticket=OMN-1 | req={REQ_A} | done\n"


def tick(at: datetime) -> ModelRuntimeTick:
    return ModelRuntimeTick(
        now=at,
        tick_id=uuid4(),
        sequence_number=1,
        scheduled_at=at,
        correlation_id=uuid4(),
        scheduler_id="fixture",
        tick_interval_ms=1000,
    )


def overlay_env(tmp_path: Path, main: Path, globs: list[str]) -> dict[str, str]:
    store = tmp_path / "schedule_store"
    (store / NODE).mkdir(parents=True)
    (store / NODE / "overlay.yaml").write_text(
        yaml.safe_dump(
            {
                "job_id": "ledger_outbox_drain",
                "run_interval_seconds": 60,
                "grace_seconds": 30,
                "ledger_paths": [str(main)],
                "lane_ledger_globs": globs,
                "publisher_argv": ["publish"],
            }
        ),
        encoding="utf-8",
    )
    return {"ONEX_SKILL_OVERLAY_ROOTS": str(store)}


def park(ledger: Path, request_id: str, queued_at: datetime) -> Path:
    path = queue(ledger, ROW, request_id, 1)
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            "2026-11-09T12:00:00Z", f"{queued_at:%Y-%m-%dT%H:%M:%SZ}"
        ),
        encoding="utf-8",
    )
    return path


def handler(
    tmp_path: Path, main: Path, publisher: Publisher, globs: list[str] | None = None
) -> HandlerLedgerOutboxDrainScheduled:
    return HandlerLedgerOutboxDrainScheduled(
        environ=overlay_env(tmp_path, main, globs or []), sender=publisher
    )


async def test_queued_row_owner_settles_on_a_later_round(tmp_path: Path) -> None:
    main = tmp_path / "main" / "ledger.md"
    lane = tmp_path / "lanes" / "dev" / "ledger.md"
    for ledger in (main, lane):
        ledger.parent.mkdir(parents=True)
        ledger.write_text("", encoding="utf-8")
    park(main, REQ_A, T0)
    park(lane, REQ_B, T0)
    pub = Publisher(["pending", "pending", "accepted", "accepted"])
    h = handler(tmp_path, main, pub, [str(tmp_path / "lanes" / "*" / "ledger.md")])
    first = await h.handle(tick(T0 + timedelta(seconds=10)))
    assert first is not None
    assert first.outcome == "completed"
    assert len(outbox_pending(main)) == len(outbox_pending(lane)) == 1
    second = await h.handle(tick(T0 + timedelta(seconds=75)))
    assert second is not None
    assert "settled=2" in second.detail
    assert outbox_pending(main) == []
    assert outbox_pending(lane) == []


async def test_queued_row_owner_tick_inside_interval_runs_nothing(
    tmp_path: Path,
) -> None:
    main = tmp_path / "ledger.md"
    park(main, REQ_A, T0)
    pub = Publisher(["pending"])
    h = handler(tmp_path, main, pub)
    assert await h.handle(tick(T0 + timedelta(seconds=10))) is not None
    calls = len(pub.calls)
    assert await h.handle(tick(T0 + timedelta(seconds=40))) is None
    assert len(pub.calls) == calls


async def test_queued_row_single_drain_lock_held_starts_no_second(
    tmp_path: Path,
) -> None:
    main = tmp_path / "ledger.md"
    park(main, REQ_A, T0)
    pub = Publisher(["accepted"])
    with (outbox_dir(main) / OUTBOX_DRAIN_LOCK_NAME).open("a+") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        event = await handler(tmp_path, main, pub).handle(
            tick(T0 + timedelta(seconds=10))
        )
    assert event is not None
    assert pub.calls == []
    assert "locked=[ledger.md]" in event.detail
    assert len(outbox_pending(main)) == 1


async def test_queued_row_drain_bound_stops_after_two_hours_and_keeps_files(
    tmp_path: Path,
) -> None:
    main = tmp_path / "ledger.md"
    path = park(main, REQ_A, T0)
    pub = Publisher(["pending"])
    h = handler(tmp_path, main, pub)
    inside = await h.handle(tick(T0 + timedelta(minutes=119)))
    assert inside is not None
    assert inside.outcome == "completed"
    assert len(pub.calls) == 1
    past = await h.handle(tick(T0 + timedelta(minutes=121)))
    assert past is not None
    assert past.outcome == "failed"
    assert "gave_up=[ledger.md=1]" in past.detail
    assert len(pub.calls) == 1
    assert path.exists()


async def test_queued_row_drain_bound_nothing_pending_sends_nothing(
    tmp_path: Path,
) -> None:
    main = tmp_path / "ledger.md"
    pub = Publisher(["accepted"])
    event = await handler(tmp_path, main, pub).handle(tick(T0))
    assert event is not None
    assert event.outcome == "completed"
    assert pub.calls == []


def test_queued_row_overlay_default_bound_is_two_hours() -> None:
    overlay = ModelLedgerOutboxDrainScheduleOverlay(
        job_id="ledger_outbox_drain",
        run_interval_seconds=60,
        grace_seconds=30,
        ledger_paths=("/x",),
        publisher_argv=("p",),
    )
    assert overlay.give_up_after_seconds == 7200
