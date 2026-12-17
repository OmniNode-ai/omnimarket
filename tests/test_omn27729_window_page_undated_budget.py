# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The undated-row count never holds a windowed page past its budget (OMN-27729)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from omnimarket.handlers import projection_read_page_window as mod


class _SlowSource:
    async def undated_window_rows(self, cfg: object, *, tenant_id: str | None) -> int:
        await asyncio.sleep(30)
        return 5


class _FastSource:
    async def undated_window_rows(self, cfg: object, *, tenant_id: str | None) -> int:
        return 5


@pytest.mark.asyncio
async def test_a_slow_count_is_left_out_and_the_page_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mod, "UNDATED_COUNT_BUDGET_SECONDS", 0.05)
    body = await mod.window_page(_SlowSource(), SimpleNamespace(), None, "7d", [1])
    assert body is not None
    assert "undated_rows" not in body
    assert body["rows_read"] == 1


@pytest.mark.asyncio
async def test_a_count_inside_its_budget_is_kept() -> None:
    body = await mod.window_page(_FastSource(), SimpleNamespace(), None, "7d", [1])
    assert body is not None
    assert body["undated_rows"] == 5
