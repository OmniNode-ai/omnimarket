# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The owed reads load through ``load_text``, so these tests stand in for its placement check (OMN-27841)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect import runtime_lane_queue_fill


@pytest.fixture(autouse=True)
def _placement_clear(monkeypatch: pytest.MonkeyPatch) -> None:
    """The placement check answers clear: these tests are about which lines are owed."""

    def clear(
        config: Any,
        queue: Any,
        env: Any,
        now: Any,
        lines: Mapping[str, str],
        limits_store: Any = None,
    ) -> tuple[dict[str, str], list[Any], list[Any]]:
        return dict(lines), [], []

    monkeypatch.setattr(runtime_lane_queue_fill, "_placement_check", clear)
