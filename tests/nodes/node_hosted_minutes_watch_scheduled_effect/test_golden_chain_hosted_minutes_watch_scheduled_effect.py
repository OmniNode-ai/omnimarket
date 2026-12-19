# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain of HandlerHostedMinutesWatchScheduled (OMN-27659): store document, settings, watch, alert, run line.

One recorded usage sample of 40,001 private minutes runs the whole chain in process: the settings come from a store
document laid over the contract defaults, the inner watch alerts once, and the run line carries the minutes and the
limit. Boundaries (billing read, ledger append, alert channel, visibility read) are injected; nothing leaves the process.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock

from omnimarket.nodes.node_hosted_minutes_watch_scheduled_effect.container.container_hosted_minutes_watch_scheduled_effect import (
    build_private_watch,
)
from omnimarket.nodes.node_hosted_minutes_watch_scheduled_effect.handlers.handler_hosted_minutes_watch_scheduled import (
    HandlerHostedMinutesWatchScheduled,
)
from omnimarket.nodes.node_hosted_minutes_watch_scheduled_effect.models import (
    ModelHostedMinutesScheduledRequest,
)
from omnimarket.nodes.node_hosted_minutes_watch_scheduled_effect.settings import (
    load_settings,
)

SAMPLE: dict[str, Any] = {
    "usageItems": [
        {
            "date": "2026-10-18T00:00:00Z",
            "product": "Actions",
            "sku": "actions_linux",
            "quantity": 40001,
            "unitType": "Minutes",
            "grossAmount": 0.048,
            "repositoryName": "private-repo-a",
        }
    ]
}


def test_golden_chain_store_document_to_one_alert_and_a_run_line(
    tmp_path: Path,
) -> None:
    store_document = {"job_id": "chain-job", "state_dir": str(tmp_path / "state")}
    billing = Mock(return_value=SAMPLE)
    sender = Mock(return_value="sent")
    now = datetime(2026, 10, 19, 12, tzinfo=UTC)
    handler = HandlerHostedMinutesWatchScheduled(
        watch=build_private_watch(
            clock=lambda: now,
            billing_reader=billing,
            ledger_appender=Mock(return_value=(True, "written")),
            alert_sender=sender,
            visibility_reader=lambda _org, _repo: "private",
        ),
        settings_loader=lambda: load_settings(lambda _overlay_id: store_document),
        clock=lambda: now,
    )
    result = handler.handle(ModelHostedMinutesScheduledRequest())
    assert result.day == date(2026, 10, 18)
    billing.assert_called_once_with("OmniNode-ai", 2026, 10)
    sender.assert_called_once()
    assert result.alert == "sent"
    assert result.run_line.startswith("hosted-minutes-watch job=chain-job ")
    assert "minutes=40001 limit=50000" in result.run_line
    assert (tmp_path / "state" / "last-run.json").exists()
