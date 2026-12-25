# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""/config offers the providers written for it, not the whole shipped list.

Failure modes:
  P1 a provider with no entry of its own is offered to add
  P2 a provider already set up vanishes because it has no entry of its own
  P3 a provider with its own entry is missing
"""

from __future__ import annotations

import pytest

from omnimarket.handlers.routing.provider_feature_flags import provider_turned_off
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
    setup_provider_traits,
)
from tests.unit.nodes.node_onex_setup_effect import tui_parts

pytestmark = pytest.mark.unit


def _screen(mine: list[str]) -> object:
    cls = next(
        c
        for part in tui_parts.modules()
        for c in vars(part).values()
        if isinstance(c, type) and "_ordered" in vars(c) and "_set_up" in vars(c)
    )
    screen = cls.__new__(cls)
    screen._set_up = lambda: mine
    return screen


def _written() -> set[str]:
    return {
        p.provider
        for p in setup_provider_traits().picker
        if provider_turned_off(p.provider) is None
    }


def test_p1_p3_only_the_written_providers_are_offered() -> None:
    listed = {p.provider for p in setup_provider_traits().picker_providers()}
    assert "deepseek" in listed - _written()  # control: there is one to leave out
    assert {e.provider for e in _screen([])._ordered()} == _written()


def test_p2_a_provider_already_set_up_stays_with_its_name() -> None:
    first = _screen(["deepseek"])._ordered()[0]
    assert (first.provider, first.label) == ("deepseek", "DeepSeek")
