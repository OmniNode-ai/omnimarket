# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26444 ruling (a): the fold path calls refresh_shared_priced_models.

The shared savings view prices runs from savings_priced_models, so the writer
must refresh that table from the manifest on every fold that carries runs, not
only on a store refresh command.  This test runs the writer's fold path with a fake adapter
(no Postgres) and asserts the refresh is called with the metering_summary
adapter before rows are stored.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch

import pytest

from omnimarket.nodes.node_projection_metering_summary.handlers.handler_metering_summary_writer import (
    MeteringSummaryProjectionWriter,
)
from omnimarket.nodes.node_projection_metering_summary.models import (
    ModelMeteringRecord,
    ModelMeteringSummaryFoldRequest,
    ModelMeteringSummaryFoldResult,
)


async def _run_blocking(fn, *args):
    return fn(*args)


@pytest.fixture
def writer():
    return MeteringSummaryProjectionWriter(run_blocking=_run_blocking)


@pytest.mark.asyncio
async def test_fold_path_calls_refresh_shared_priced_models(writer):
    call_order = []

    async def refresh(*args, **kwargs):
        call_order.append("refresh")

    def handle(*args, **kwargs):
        call_order.append("handle")
        return ModelMeteringSummaryFoldResult(rows=())

    with (
        patch(
            "omnimarket.nodes.node_projection_metering_summary.handlers"
            ".handler_metering_summary_writer.HandlerProjectionMeteringSummary"
        ) as mock_handler_cls,
        patch(
            "omnimarket.nodes.node_projection_metering_summary.handlers"
            ".handler_metering_summary_writer.refresh_shared_priced_models",
            new_callable=AsyncMock,
            side_effect=refresh,
        ) as mock_refresh,
    ):
        mock_handler_cls.return_value.handle.side_effect = handle
        # A fold that carries a run: one with none reads no run and sends no fill.
        request = ModelMeteringSummaryFoldRequest(
            tenant_id="test-tenant",
            records=(
                ModelMeteringRecord(
                    correlation_id="run-1",
                    occurred_at=datetime(2026, 11, 29, 11, tzinfo=UTC),
                ),
            ),
            baseline_model="claude-opus-4.1",
            as_of=datetime(2026, 11, 29, 12, tzinfo=UTC),
        )
        await writer._project(request)
        assert call_order == ["refresh", "handle"]
        mock_refresh.assert_called_once()
        adapter_arg = mock_refresh.call_args[0][0]
        assert adapter_arg is writer.db_for("metering_summary")
