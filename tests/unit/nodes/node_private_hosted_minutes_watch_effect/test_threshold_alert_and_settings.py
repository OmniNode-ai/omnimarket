# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The threshold alert on a recorded usage sample, with the alert target and the threshold from the settings store (OMN-27659)."""

from __future__ import annotations

import subprocess
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

from omnimarket.nodes.node_private_hosted_minutes_watch_effect.handlers import (
    handler_private_hosted_minutes_watch as module,
)
from omnimarket.nodes.node_private_hosted_minutes_watch_effect.models import (
    ModelHostedMinutesOverlay,
    ModelHostedMinutesWatchRequest,
)

pytestmark = pytest.mark.unit

DAY = date(2026, 10, 18)
NOW = datetime(2026, 10, 19, 12, tzinfo=UTC)
ROOT = Path(__file__).resolve().parents[4]
SET_CONTRACT = (
    ROOT / "src/omnimarket/nodes/node_overlay_setting_set_effect/contract.yaml"
)
NODE = "node_private_hosted_minutes_watch_effect"


def overlay() -> ModelHostedMinutesOverlay:
    return ModelHostedMinutesOverlay(
        included_minutes=50000,
        alert_fraction=0.8,
        alert_channel_lib="/store/alert-channel.sh",
        alert_channel_env_file="/store/alerts.env",
    )


def usage(minutes: float) -> dict[str, object]:
    """One recorded usage reading: one private repository's billed minutes for the checked day."""
    return {
        "usageItems": [
            {
                "date": "2026-10-18T00:00:00Z",
                "product": "Actions",
                "sku": "actions_linux",
                "quantity": minutes,
                "unitType": "Minutes",
                "pricePerUnit": 0.008,
                "grossAmount": 1.0,
                "discountAmount": 1.0,
                "netAmount": 0,
                "organizationName": "OmniNode-ai",
                "repositoryName": "private-repo-a",
            }
        ]
    }


def run_watch(tmp_path: Path, minutes: float, monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Run the handler as the unit wires it: no injected alert sender, so the overlay's target is what runs."""
    run = Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))
    monkeypatch.setattr(module.subprocess, "run", run)
    monkeypatch.delenv("ONEX_ALERT_CHANNEL_LIB", raising=False)
    monkeypatch.delenv("ONEX_ALERT_CHANNEL_ENV_FILE", raising=False)
    handler = module.HandlerPrivateHostedMinutesWatch(
        billing_reader=lambda _org, _year, _month: usage(minutes),
        ledger_appender=lambda _row, _day: (True, "written"),
        clock=lambda: NOW,
        visibility_reader=lambda _org, _repo: "private",
        overlay_loader=overlay,
    )
    handler.handle(
        ModelHostedMinutesWatchRequest(day=DAY, state_dir=tmp_path / "state")
    )
    return run


def test_golden_a_reading_over_the_threshold_alerts_once_naming_minutes_and_limit_through_the_stored_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = run_watch(tmp_path, 40001, monkeypatch)
    run.assert_called_once()
    argv = run.call_args.args[0]
    assert argv[4:6] == ["/store/alerts.env", "/store/alert-channel.sh"]
    assert "40001" in argv[7]
    assert "50000" in argv[7]


def test_golden_a_reading_at_exactly_80_percent_alerts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run_watch(tmp_path, 40000, monkeypatch).call_count == 1


def test_error_a_reading_under_the_threshold_raises_no_alert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run_watch(tmp_path, 39999, monkeypatch).call_count == 0


def test_error_the_alert_target_is_the_stores_and_not_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Mock(side_effect=AssertionError("unexpected process"))
    monkeypatch.setattr(module.subprocess, "run", run)
    monkeypatch.setenv("ONEX_ALERT_CHANNEL_LIB", "/env/alert-channel.sh")
    without_target = ModelHostedMinutesOverlay(
        included_minutes=50000, alert_fraction=0.8
    )
    assert module.send_alert("text", without_target) == "unconfigured"
    run.assert_not_called()


def declared_rows() -> dict[str, dict[str, object]]:
    rows = yaml.safe_load(SET_CONTRACT.read_text())["settable_settings"]
    return {r["key"]: r for r in rows if r["overlay_id"] == NODE}


@pytest.mark.parametrize(
    "key",
    [
        "included_minutes",
        "alert_fraction",
        "alert_channel_lib",
        "alert_channel_env_file",
    ],
)
def test_golden_each_setting_the_watch_reads_is_declared_settable(key: str) -> None:
    row = declared_rows()[key]
    assert row["path"] == key
    assert row["loader_asserted"] is False
    assert row["document_model"] == (
        "omnimarket.nodes.node_private_hosted_minutes_watch_effect.models."
        "model_hosted_minutes_overlay:ModelHostedMinutesOverlay"
    )
    assert row["first_document"] == {}
