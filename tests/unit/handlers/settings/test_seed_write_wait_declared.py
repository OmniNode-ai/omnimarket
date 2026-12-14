# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The seed's write waits for the store to show the record inside a ceiling the node contract declares (OMN-27421)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from contextlib import asynccontextmanager
from typing import Any

import click
import pytest

from omnimarket.handlers.settings import settings_cli
from omnimarket.nodes.node_overlay_setting_set_effect.runtime_overlay_setting_set import (
    _contract,
)

RECORD = {"overlay_id": "ov", "digest": "d-new"}


class _Table:
    """A table that shows the record only after ``agrees_after`` refreshes (None: never)."""

    def __init__(self, agrees_after: int | None) -> None:
        self.agrees_after = agrees_after
        self.refreshes = 0

    async def refresh(self) -> None:
        self.refreshes += 1

    async def read_current(self, overlay_id: str) -> Mapping[str, Any] | None:
        if self.agrees_after is not None and self.refreshes >= self.agrees_after:
            return {"digest": "d-new"}
        return None


class _Bus:
    def __init__(self) -> None:
        self.published: list[str] = []

    async def publish(self, topic: str, key: bytes, value: bytes) -> None:
        self.published.append(topic)


def _wiring(bus: _Bus) -> Any:
    @asynccontextmanager
    async def open_bus() -> Any:
        yield bus

    return (open_bus, "loaded-topic")


def test_the_contract_declares_the_seed_write_wait_and_poll() -> None:
    config = _contract()["config"]
    assert float(config["write_agree_wait_s"]) > 0
    assert (
        0 < float(config["write_agree_poll_s"]) <= float(config["write_agree_wait_s"])
    )


def test_a_record_the_store_shows_after_the_old_poll_interval_is_seen_within_the_ceiling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The store agrees at the fourth refresh. With a one second poll that is three seconds in; the declared poll is
    # shorter, so the write completes inside the declared ceiling.
    config = dict(_contract()["config"])
    config.update(write_agree_wait_s=2.0, write_agree_poll_s=0.01)
    monkeypatch.setattr(
        settings_cli, "_contract", lambda: {**_contract(), "config": config}
    )
    table = _Table(agrees_after=4)
    write = settings_cli._live_seed_write(
        click.Context(click.Command("x"), obj={}), table, _wiring(_Bus())
    )
    started = time.monotonic()
    asyncio.run(asyncio.wait_for(write(RECORD), timeout=5))
    assert table.refreshes == 4
    assert time.monotonic() - started < 1.5


def test_a_store_that_never_agrees_ends_the_wait_at_the_declared_ceiling_and_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = dict(_contract()["config"])
    config.update(write_agree_wait_s=0.2, write_agree_poll_s=0.05)
    monkeypatch.setattr(
        settings_cli, "_contract", lambda: {**_contract(), "config": config}
    )
    write = settings_cli._live_seed_write(
        click.Context(click.Command("x"), obj={}),
        _Table(agrees_after=None),
        _wiring(_Bus()),
    )
    started = time.monotonic()
    with pytest.raises(click.ClickException, match="ov"):
        asyncio.run(asyncio.wait_for(write(RECORD), timeout=5))
    assert time.monotonic() - started < 2
