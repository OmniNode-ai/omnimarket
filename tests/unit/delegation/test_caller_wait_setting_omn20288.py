# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How long a delegate call in an agent's shell waits is a settings store number (OMN-20288)."""

from __future__ import annotations

import importlib
import json

import pytest

from omnimarket.handlers.delegation_caller_bound_reader import read_caller_wait_seconds
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from tests.unit.delegation.test_caller_in_flight_setting import _declare, _set, _Store
from tests.unit.nodes.node_overlay_setting_set.support import build

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("store", "expected"),
    [
        (None, None),
        (_Store(), None),
        (_Store({"document": {"runs_in_flight": 3}}), None),
        (_Store({"document": {"runs_in_flight": 3, "wait_seconds": 40}}), 40),
        (_Store({"document": {"runs_in_flight": 3, "wait_seconds": 0}}), None),
        (_Store(error=ConnectionError("unreachable")), None),
    ],
)
def test_the_client_gets_the_stored_time_or_none(
    monkeypatch: pytest.MonkeyPatch, store: _Store | None, expected: int | None
) -> None:
    _declare(monkeypatch, store)
    assert read_caller_wait_seconds() == expected


def test_delegate_shell_wait_setting_is_read_by_the_caller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The client is in another repository: it imports the reader by these two names and passes nothing."""
    _declare(
        monkeypatch,
        _Store({"document": {"runs_in_flight": 3, "wait_seconds": 40}}),
    )
    module = importlib.import_module(
        "omnimarket.handlers.delegation_caller_bound_reader"
    )
    assert module.read_caller_wait_seconds() == 40


async def test_the_store_takes_both_numbers_as_one_document() -> None:
    handler, bus, _ = build(live={})
    document = {"runs_in_flight": 4, "wait_seconds": 40}
    result = await handler.handle(_set(document))
    ((_, raw),) = bus.on(result.loaded_topic)
    assert json.loads(raw)["document"] == document


@pytest.mark.parametrize("seconds", [0, -1, "40", 2.5, True])
async def test_the_store_refuses_a_time_that_is_no_whole_number_of_seconds(
    seconds: object,
) -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_set({"runs_in_flight": 4, "wait_seconds": seconds}))
    assert bus.published == []
