# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``record_when_due`` runs only when due for the working folder."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import pytest

from omnimarket.handlers.bus_binding import outbox
from omnimarket.nodes.node_concord_ledger_effect.handlers import (
    handler_concord_ledger,
)
from omnimarket.nodes.node_concord_ledger_effect.handlers.handler_concord_ledger import (
    HandlerConcordLedger,
)
from omnimarket.nodes.node_concord_ledger_effect.models.model_concord_ledger import (
    EnumConcordLedgerMode,
    ModelConcordLedgerRequest,
    ModelConcordLedgerSettings,
)
from tests.nodes.node_concord_ledger_effect.support import (
    NOW,
    Concord,
    Ledger,
    message,
    overrides,
)

NODE = "node_concord_ledger_effect"
HALF = timedelta(seconds=150)


def _mark_folder(state_root: Path, workspace_root: str = "") -> Path:
    scope = uuid5(
        NAMESPACE_URL,
        json.dumps([str(Path.cwd()), workspace_root, "dev", "dev"]),
    )
    return state_root / NODE / "starts" / str(scope)


def _mark(state_root: Path) -> Path:
    return _mark_folder(state_root) / "last_start"


class CountingOpener:
    def __init__(self, ledger: Ledger, *, fail: bool = False) -> None:
        self.ledger = ledger
        self.fail = fail
        self.calls = 0

    @asynccontextmanager
    async def __call__(
        self, _settings: ModelConcordLedgerSettings
    ) -> AsyncIterator[Ledger]:
        self.calls += 1
        if self.fail:
            raise RuntimeError("bus down")
        async with self.ledger.opened(_settings) as opened:
            yield opened


def _request(
    mode: EnumConcordLedgerMode,
    concord: Concord,
    state_root: Path,
    now: datetime,
    **more: object,
) -> ModelConcordLedgerRequest:
    return ModelConcordLedgerRequest(
        mode=mode,
        now=now,
        settings=overrides(
            concord, state_root=str(state_root), check_min_age_seconds=300, **more
        ),
    )


def _setup(
    tmp_path: Path,
) -> tuple[Concord, Ledger, CountingOpener, HandlerConcordLedger]:
    concord = Concord(tmp_path, [message("m1", "hello")])
    ledger = Ledger(tmp_path)
    opener = CountingOpener(ledger)
    return concord, ledger, opener, HandlerConcordLedger(ledger_opener=opener)


async def test_first_start_when_due_runs_and_writes_mark(tmp_path: Path) -> None:
    concord, _ledger, opener, handler = _setup(tmp_path)
    result = await handler.handle(
        _request(EnumConcordLedgerMode.RECORD_WHEN_DUE, concord, tmp_path, NOW)
    )
    assert result.status == "ok"
    assert not result.not_due
    assert opener.calls == 1
    assert _mark(tmp_path).read_text(encoding="utf-8") == NOW.isoformat()


async def test_second_start_one_second_later_not_due_and_opens_nothing(
    tmp_path: Path,
) -> None:
    concord, _ledger, opener, handler = _setup(tmp_path)
    await handler.handle(
        _request(EnumConcordLedgerMode.RECORD_WHEN_DUE, concord, tmp_path, NOW)
    )
    result = await handler.handle(
        _request(
            EnumConcordLedgerMode.RECORD_WHEN_DUE,
            concord,
            tmp_path,
            NOW + timedelta(seconds=1),
        )
    )
    assert result.status == "ok"
    assert result.not_due
    assert opener.calls == 1


async def test_start_after_exactly_half_check_min_age_runs(tmp_path: Path) -> None:
    concord, _ledger, opener, handler = _setup(tmp_path)
    await handler.handle(
        _request(EnumConcordLedgerMode.RECORD_WHEN_DUE, concord, tmp_path, NOW)
    )
    result = await handler.handle(
        _request(EnumConcordLedgerMode.RECORD_WHEN_DUE, concord, tmp_path, NOW + HALF)
    )
    assert result.status == "ok"
    assert not result.not_due
    assert opener.calls == 2
    assert _mark(tmp_path).read_text(encoding="utf-8") == (NOW + HALF).isoformat()


async def test_broken_mark_runs(tmp_path: Path) -> None:
    concord, _ledger, opener, handler = _setup(tmp_path)
    await handler.handle(
        _request(EnumConcordLedgerMode.RECORD_WHEN_DUE, concord, tmp_path, NOW)
    )
    _mark(tmp_path).write_text("not-a-date", encoding="utf-8")
    result = await handler.handle(
        _request(
            EnumConcordLedgerMode.RECORD_WHEN_DUE,
            concord,
            tmp_path,
            NOW + timedelta(seconds=1),
        )
    )
    assert result.status == "ok"
    assert not result.not_due
    assert opener.calls == 2


async def test_mark_without_zone_runs(tmp_path: Path) -> None:
    concord, _ledger, opener, handler = _setup(tmp_path)
    await handler.handle(
        _request(EnumConcordLedgerMode.RECORD_WHEN_DUE, concord, tmp_path, NOW)
    )
    _mark(tmp_path).write_text(NOW.replace(tzinfo=None).isoformat(), encoding="utf-8")
    result = await handler.handle(
        _request(
            EnumConcordLedgerMode.RECORD_WHEN_DUE,
            concord,
            tmp_path,
            NOW + timedelta(seconds=1),
        )
    )
    assert result.status == "ok"
    assert not result.not_due
    assert opener.calls == 2


async def test_mark_in_future_runs(tmp_path: Path) -> None:
    concord, _ledger, opener, handler = _setup(tmp_path)
    await handler.handle(
        _request(EnumConcordLedgerMode.RECORD_WHEN_DUE, concord, tmp_path, NOW)
    )
    _mark(tmp_path).write_text((NOW + timedelta(hours=1)).isoformat(), encoding="utf-8")
    result = await handler.handle(
        _request(
            EnumConcordLedgerMode.RECORD_WHEN_DUE,
            concord,
            tmp_path,
            NOW + timedelta(seconds=1),
        )
    )
    assert result.status == "ok"
    assert not result.not_due
    assert opener.calls == 2


@pytest.mark.parametrize("later", [timedelta(microseconds=2), timedelta(seconds=149)])
async def test_start_stamped_just_before_the_mark_is_not_due(
    tmp_path: Path, later: timedelta
) -> None:
    """The time is stamped before the lock: the later stamp may take the lock first."""
    concord, _ledger, opener, handler = _setup(tmp_path)
    first = await handler.handle(
        _request(EnumConcordLedgerMode.RECORD_WHEN_DUE, concord, tmp_path, NOW + later)
    )
    second = await handler.handle(
        _request(EnumConcordLedgerMode.RECORD_WHEN_DUE, concord, tmp_path, NOW)
    )
    assert not first.not_due
    assert second.status == "ok"
    assert second.not_due
    assert opener.calls == 1
    assert _mark(tmp_path).read_text(encoding="utf-8") == (NOW + later).isoformat()


async def test_mark_half_the_age_ahead_runs(tmp_path: Path) -> None:
    concord, _ledger, opener, handler = _setup(tmp_path)
    for now in (NOW + timedelta(seconds=150), NOW):
        result = await handler.handle(
            _request(EnumConcordLedgerMode.RECORD_WHEN_DUE, concord, tmp_path, now)
        )
        assert not result.not_due
    assert opener.calls == 2


async def test_start_while_lock_held_not_due_and_opens_nothing(tmp_path: Path) -> None:
    concord, _ledger, opener, handler = _setup(tmp_path)
    folder = _mark_folder(tmp_path)
    outbox.outbox_dir(folder).mkdir(parents=True, exist_ok=True)
    with outbox.try_hold_drain_lock(folder) as held:
        assert held
        result = await handler.handle(
            _request(EnumConcordLedgerMode.RECORD_WHEN_DUE, concord, tmp_path, NOW)
        )
    assert result.status == "ok"
    assert result.not_due
    assert opener.calls == 0


async def test_second_start_while_mark_is_being_written_is_not_due(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    concord, _ledger, opener, handler = _setup(tmp_path)
    request = _request(EnumConcordLedgerMode.RECORD_WHEN_DUE, concord, tmp_path, NOW)
    real_write = handler_concord_ledger.write_atomic
    second: list[bool] = []
    entered: list[Path] = []

    def write_while_another_starts(path: Path, body: bytes) -> None:
        if path.name == "last_start" and not entered:
            entered.append(path)
            with ThreadPoolExecutor(max_workers=1) as pool:
                other = pool.submit(asyncio.run, handler.handle(request)).result()
            second.append(other.not_due)
        real_write(path, body)

    monkeypatch.setattr(
        handler_concord_ledger, "write_atomic", write_while_another_starts
    )
    result = await handler.handle(request)
    assert not result.not_due
    assert second == [True]
    assert opener.calls == 1


async def test_another_working_folder_has_its_own_mark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    concord, _ledger, opener, handler = _setup(tmp_path)
    await handler.handle(
        _request(EnumConcordLedgerMode.RECORD_WHEN_DUE, concord, tmp_path, NOW)
    )
    first_mark = _mark(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.chdir(other)
    result = await handler.handle(
        _request(
            EnumConcordLedgerMode.RECORD_WHEN_DUE,
            concord,
            tmp_path,
            NOW + timedelta(seconds=1),
        )
    )
    assert result.status == "ok"
    assert not result.not_due
    assert opener.calls == 2
    assert first_mark.read_text(encoding="utf-8") == NOW.isoformat()


async def test_record_right_after_start_runs_and_leaves_mark_unchanged(
    tmp_path: Path,
) -> None:
    concord, _ledger, opener, handler = _setup(tmp_path)
    await handler.handle(
        _request(EnumConcordLedgerMode.RECORD_WHEN_DUE, concord, tmp_path, NOW)
    )
    before = _mark(tmp_path).read_text(encoding="utf-8")
    result = await handler.handle(
        _request(
            EnumConcordLedgerMode.RECORD, concord, tmp_path, NOW + timedelta(seconds=1)
        )
    )
    assert result.status == "ok"
    assert not result.not_due
    assert opener.calls == 2
    assert _mark(tmp_path).read_text(encoding="utf-8") == before


async def test_unusable_state_root_answers_failed(tmp_path: Path) -> None:
    concord, _ledger, opener, handler = _setup(tmp_path)
    blocker = tmp_path / "blocker"
    blocker.write_text("file", encoding="utf-8")
    result = await handler.handle(
        _request(EnumConcordLedgerMode.RECORD_WHEN_DUE, concord, blocker, NOW)
    )
    assert result.status == "failed"
    assert result.error
    assert opener.calls == 0


async def test_failed_ledger_open_still_leaves_mark(tmp_path: Path) -> None:
    concord = Concord(tmp_path, [message("m1", "hello")])
    opener = CountingOpener(Ledger(tmp_path), fail=True)
    handler = HandlerConcordLedger(ledger_opener=opener)
    result = await handler.handle(
        _request(EnumConcordLedgerMode.RECORD_WHEN_DUE, concord, tmp_path, NOW)
    )
    assert result.status == "failed"
    assert _mark(tmp_path).read_text(encoding="utf-8") == NOW.isoformat()


@pytest.mark.parametrize("unreadable", ["not_utf8", "no_read_permission"])
async def test_starts_when_due_over_a_mark_that_cannot_be_read(
    tmp_path: Path, unreadable: str
) -> None:
    if unreadable == "no_read_permission" and os.geteuid() == 0:
        pytest.skip("root reads a file without read permission")
    concord, _ledger, opener, handler = _setup(tmp_path)
    outbox.outbox_dir(_mark_folder(tmp_path)).mkdir(parents=True, exist_ok=True)
    mark = _mark(tmp_path)
    if unreadable == "not_utf8":
        mark.write_bytes(b"\xff\xfe\x00")
    else:
        mark.write_text(NOW.isoformat(), encoding="utf-8")
        mark.chmod(0)
    now = NOW + timedelta(seconds=1)
    result = await handler.handle(
        _request(EnumConcordLedgerMode.RECORD_WHEN_DUE, concord, tmp_path, now)
    )
    assert result.status == "ok"
    assert not result.not_due
    assert opener.calls == 1
    assert mark.read_text(encoding="utf-8") == now.isoformat()


async def test_starts_when_due_fails_when_the_mark_cannot_be_written(
    tmp_path: Path,
) -> None:
    concord, _ledger, opener, handler = _setup(tmp_path)
    _mark(tmp_path).mkdir(parents=True)
    result = await handler.handle(
        _request(EnumConcordLedgerMode.RECORD_WHEN_DUE, concord, tmp_path, NOW)
    )
    assert result.status == "failed"
    assert "IsADirectoryError" in result.error
    assert opener.calls == 0
