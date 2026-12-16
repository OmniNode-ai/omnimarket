# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scheduled hosted minutes watch: the 80 percent of 50,000 threshold, its settings and its contract.

The settings (job id, interval, grace, org, state directory) come from the contract's own defaults through the
settings store, so the node needs no overlay file (OMN-27659).
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import yaml

from omnimarket.nodes.node_hosted_minutes_watch_scheduled_effect import settings
from omnimarket.nodes.node_hosted_minutes_watch_scheduled_effect.container.container_hosted_minutes_watch_scheduled_effect import (
    build_private_watch,
)
from omnimarket.nodes.node_hosted_minutes_watch_scheduled_effect.handlers.handler_hosted_minutes_watch_scheduled import (
    HandlerHostedMinutesWatchScheduled,
)
from omnimarket.nodes.node_hosted_minutes_watch_scheduled_effect.models import (
    ModelHostedMinutesScheduledRequest,
    ModelHostedMinutesScheduledSettings,
)
from omnimarket.nodes.node_trigger_declaration_check_effect.handlers.handler_trigger_declaration_check import (
    HandlerTriggerDeclarationCheck,
)
from omnimarket.nodes.node_trigger_declaration_check_effect.models import (
    ModelTriggerCheckRequest,
)

ROOT = Path(__file__).resolve().parents[4]
NODE = "node_hosted_minutes_watch_scheduled_effect"
CONTRACT = f"src/omnimarket/nodes/{NODE}/contract.yaml"
DAY = date(2026, 10, 18)
NOW = datetime(2026, 10, 19, 12, tzinfo=UTC)
FIVE = {"job_id", "run_interval_seconds", "grace_seconds", "org", "state_dir"}


def usage(minutes: float) -> dict[str, Any]:
    """A recorded billing reading: one private repository's hosted minutes on the checked day."""
    return {
        "usageItems": [
            {
                "date": "2026-10-18T00:00:00Z",
                "product": "Actions",
                "sku": "actions_linux",
                "quantity": minutes,
                "unitType": "Minutes",
                "pricePerUnit": 0.008,
                "grossAmount": 0.048,
                "discountAmount": 0.048,
                "netAmount": 0,
                "organizationName": "OmniNode-ai",
                "repositoryName": "private-repo-a",
            }
        ]
    }


def run(tmp_path: Path, minutes: float, **extra: Any):
    sender = Mock(return_value="sent")
    configured = ModelHostedMinutesScheduledSettings(
        job_id="hosted-minutes-watch",
        run_interval_seconds=86400,
        grace_seconds=3600,
        org="OmniNode-ai",
        state_dir=tmp_path / "state",
    )
    watch = build_private_watch(
        clock=lambda: NOW,
        billing_reader=Mock(return_value=usage(minutes)),
        ledger_appender=Mock(return_value=(True, "written")),
        alert_sender=sender,
        visibility_reader=lambda _org, _repo: "private",
        **extra,
    )
    handler = HandlerHostedMinutesWatchScheduled(
        watch=watch, settings_loader=lambda: configured, clock=lambda: NOW
    )
    return handler.handle(ModelHostedMinutesScheduledRequest(day=DAY)), sender


def test_at_40001_minutes_one_alert_names_minutes_and_limit(tmp_path: Path) -> None:
    result, sender = run(tmp_path, 40001)
    assert result.alert == "sent"
    sender.assert_called_once()
    text = sender.call_args.args[0]
    assert "40001" in text
    assert "50000" in text
    assert result.private_month_minutes == 40001
    assert result.limit_minutes == 50000
    for part in ("job=hosted-minutes-watch", "40001", "50000", "alert=sent"):
        assert part in result.run_line


def test_at_exactly_80_percent_alerts(tmp_path: Path) -> None:
    result, sender = run(tmp_path, 40000)
    assert result.alert == "sent"
    sender.assert_called_once()


def test_below_80_percent_raises_no_alert(tmp_path: Path) -> None:
    result, sender = run(tmp_path, 39999)
    assert result.alert == "none"
    sender.assert_not_called()
    assert "alert=none" in result.run_line


def test_a_repeat_run_does_not_alert_twice(tmp_path: Path) -> None:
    run(tmp_path, 40001)
    again, sender = run(tmp_path, 40001)
    assert again.alert == "already-sent"
    sender.assert_not_called()


def test_the_run_writes_a_heartbeat_the_next_run_reads(tmp_path: Path) -> None:
    first, _ = run(tmp_path, 100)
    assert first.overdue is False
    beat = json.loads((tmp_path / "state" / "last-run.json").read_text())
    assert beat["ran_at"] == "2026-10-19T12:00:00Z"


def test_a_heartbeat_older_than_interval_plus_grace_reads_overdue(
    tmp_path: Path,
) -> None:
    state = tmp_path / "state"
    state.mkdir()
    (state / "last-run.json").write_text(json.dumps({"ran_at": "2026-10-17T00:00:00Z"}))
    result, _ = run(tmp_path, 100)
    assert result.overdue is True
    assert "overdue=true" in result.run_line


def test_no_stored_document_gives_the_contract_defaults() -> None:
    defaults = settings.contract_defaults()
    assert set(defaults) == FIVE
    loaded = settings.load_settings(lambda _overlay_id: None)
    assert loaded.job_id == defaults["job_id"]
    assert loaded.run_interval_seconds == defaults["run_interval_seconds"]
    assert loaded.grace_seconds == defaults["grace_seconds"]
    assert loaded.org == defaults["org"]
    assert loaded.state_dir == Path(defaults["state_dir"])


def test_a_stored_key_replaces_only_its_own_default() -> None:
    defaults = settings.contract_defaults()
    loaded = settings.load_settings(lambda _overlay_id: {"org": "Other"})
    assert loaded.org == "Other"
    assert loaded.job_id == defaults["job_id"]
    assert loaded.grace_seconds == defaults["grace_seconds"]


def test_the_limit_and_fraction_are_the_cloud_owner_values() -> None:
    assert settings.INCLUDED_MINUTES == 50000
    assert settings.ALERT_FRACTION == 0.8


def test_the_contract_declares_defaults_and_a_schedule() -> None:
    contract = yaml.safe_load((ROOT / CONTRACT).read_text("utf-8"))
    assert set(contract["settings"]["defaults"]) == FIVE
    assert contract["settings"]["store_overlay_id"] == NODE
    assert contract["schedule"]


def test_the_trigger_declaration_check_finds_the_schedule() -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(root=str(ROOT), contracts=(CONTRACT,))
    )
    assert result.findings == ()


def test_the_node_ships_no_overlay_file() -> None:
    assert not (ROOT / "src/omnimarket/nodes" / NODE / "overlay.yaml").exists()
    assert not (ROOT / "src/omnimarket/nodes" / NODE / "overlay.example.yaml").exists()
