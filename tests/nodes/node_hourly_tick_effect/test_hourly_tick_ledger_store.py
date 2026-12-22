# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hourly tick keeps its state as ledger rows, so a host with no checkpoint file ticks.

Measured 2026-12-14 (OMN-26653): the tick fired on a lab host and prepare ended in
``FileNotFoundError`` on the 6 MB checkpoint markdown that exists only on the host it had always
run on. The checkpoint, the sweep pointer and the completion line are now STATUS rows of
``lane=hourly-tick`` in the work ledger, which every host writes through the bus.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from omnimarket.nodes.node_hourly_tick_effect.handlers import (
    ledger_tick_store as store_mod,
)
from omnimarket.nodes.node_hourly_tick_effect.handlers.handler_hourly_tick import (
    HandlerHourlyTick,
)
from omnimarket.nodes.node_hourly_tick_effect.handlers.ledger_tick_store import (
    LedgerTickStore,
)
from omnimarket.nodes.node_hourly_tick_effect.models.model_hourly_tick import (
    ModelHourlyTickRequest,
)

pytestmark = pytest.mark.unit

NOW = "2026-12-14T21:40:57Z"
WORK_ROWS = (
    "2026-12-14T20:10:00Z | CLAIM | lane=old | before the window",
    "2026-12-14T20:45:00Z | TERMINAL | lane=lane-a | ticket=OMN-1 | inside",
    "2026-12-14T21:10:00Z | CLAIM | lane=lane-b | inside",
)


def row(ts: str, lane: str, state: str, since: str, text: str) -> str:
    return f"{ts} | STATUS | lane={lane} | state={state} | sweep_since={since} | {text}"


@pytest.fixture
def appended(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The rows the bus append path was handed; the bus itself is not reachable from a unit test."""
    sent: list[str] = []

    def fake(row_text: str, **_: object) -> tuple[bool, str]:
        sent.append(row_text)
        return True, "accepted"

    monkeypatch.setattr(store_mod, "append_row_via_bus", fake)
    return sent


def request(home: Path, **kwargs: object) -> ModelHourlyTickRequest:
    return ModelHourlyTickRequest.model_validate(
        {"registry_root": str(home), "now": NOW, "fireId": "fire-1", **kwargs}
    )


def reader(*rows: str) -> Callable[[str, int], Sequence[str]]:
    return lambda _reader, _hours: rows


def test_store_with_no_hourly_rows_is_empty_not_an_error() -> None:
    bare = LedgerTickStore(list(WORK_ROWS))
    assert (bare.last_checkpoint(), bare.sweep_pointer()) == (None, None)
    assert LedgerTickStore([]).last_checkpoint() is None


def test_store_reads_the_newest_checkpoint_and_pointer_and_ignores_look_alikes() -> (
    None
):
    store = LedgerTickStore(
        [
            row(
                "2026-12-14T19:00:00Z",
                "hourly-tick",
                "hourly-checkpoint",
                "2026-12-14T18:00:00Z",
                "first",
            ),
            row(
                "2026-12-14T20:00:00Z",
                "hourly-tick",
                "hourly-checkpoint",
                "2026-12-14T19:00:00Z",
                "second",
            ),
            row(
                "2026-12-14T20:00:00Z",
                "hourly-tick",
                "hourly-sweep-pointer",
                "2026-12-14T20:00:00Z",
                "pointer",
            ),
            # near misses: another lane, and the words only in free text
            row(
                "2026-12-14T21:00:00Z",
                "other",
                "hourly-checkpoint",
                "2026-12-14T21:00:00Z",
                "x",
            ),
            "2026-12-14T21:05:00Z | STATUS | lane=other | saw lane=hourly-tick state=hourly-checkpoint",
        ]
    )
    assert store.last_checkpoint() == "2026-12-14T20:00:00Z"
    assert store.sweep_pointer() == "2026-12-14T20:00:00Z"


def test_prepare_on_a_host_with_no_checkpoint_file_reads_one_hour_back(
    tmp_path: Path, appended: list[str]
) -> None:
    """The measured failure: no checkpoint file and no pointer file on this host."""
    handler = HandlerHourlyTick(read_rows=reader(*WORK_ROWS))
    prepared = asyncio.run(handler.handle(request(tmp_path)))
    assert not (tmp_path / ".claude_scratch").exists()
    assert prepared.state.prev == "2026-12-14T20:40:57Z"
    assert prepared.state.sweep_since == "2026-12-14T20:40:57Z"
    assert (prepared.state.rows, prepared.state.terminal) == (2, 1)
    assert prepared.state.lanes == "lane=lane-a"
    assert prepared.sweep_request is not None
    assert "lane-b" in prepared.sweep_request.facts
    assert len(appended) == 1
    assert "state=hourly-checkpoint" in appended[0]
    assert appended[0].startswith(NOW)


def test_record_moves_the_pointer_and_writes_the_completion_as_rows(
    tmp_path: Path, appended: list[str]
) -> None:
    handler = HandlerHourlyTick(read_rows=reader(*WORK_ROWS))
    prepared = asyncio.run(handler.handle(request(tmp_path)))
    done = asyncio.run(
        handler.handle(
            request(
                tmp_path,
                operation="record",
                correlation_id=prepared.correlation_id,
                state=prepared.state.model_dump(),
                sweep={
                    "collected": 4,
                    "needing": 2,
                    "accepted": 2,
                    "held": 0,
                    "failed": False,
                },
            )
        )
    )
    assert done.phase == "completed"
    assert [r.split(" | ")[3] for r in appended] == [
        "state=hourly-checkpoint",
        "state=hourly-sweep-pointer",
        "state=hourly-completion",
    ]
    payload = json.loads(
        (tmp_path / ".onex_state/morning-workflows/results/fire-1.json").read_text()
    )
    assert payload["phase"] == "completed"


def test_failed_sweep_read_leaves_the_pointer_where_it_was(
    tmp_path: Path, appended: list[str]
) -> None:
    """Positive control for the pointer: a failed Linear read must not move it (OMN-20047)."""
    handler = HandlerHourlyTick(read_rows=reader(*WORK_ROWS))
    prepared = asyncio.run(handler.handle(request(tmp_path)))
    done = asyncio.run(
        handler.handle(
            request(
                tmp_path,
                operation="record",
                correlation_id=prepared.correlation_id,
                state=prepared.state.model_dump(),
                sweep={"failed": True, "error_class": "transport"},
            )
        )
    )
    assert done.phase == "degraded"
    assert not any("state=hourly-sweep-pointer" in r for r in appended)


def test_a_refused_ledger_append_fails_the_tick_loudly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        store_mod,
        "append_row_via_bus",
        lambda *_a, **_k: (False, "ledger host refused"),
    )
    with pytest.raises(OSError, match="refused"):
        asyncio.run(
            HandlerHourlyTick(read_rows=reader(*WORK_ROWS)).handle(request(tmp_path))
        )
