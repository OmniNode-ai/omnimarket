# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The install-silence alert reads its settings through the settings store, never a file (OMN-26658).

Exemplar: node_build_delegation_checks (overlay.required false, defaults beside the node, settable_settings declared by
node_overlay_setting_set_effect) and the store reader of node_delegation_check_probe_effect (a store document, or None).
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.lab_alarm_delivery import (
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.nodes.node_hook_install_silence_alert_effect.handlers import (
    HandlerHookInstallSilenceAlert,
)
from omnimarket.nodes.node_hook_install_silence_alert_effect.models import (
    EnumSilenceOutcome,
    ModelHookInstallSilenceTrigger,
)
from omnimarket.nodes.node_hook_install_silence_alert_effect.overlay import (
    NODE_NAME,
    contract_defaults,
    load_settings,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    load_settable_settings,
)

NODE_DIR = (
    Path(__file__).parents[3]
    / "src/omnimarket/nodes/node_hook_install_silence_alert_effect"
)
SET_CONTRACT = (
    Path(__file__).parents[3]
    / "src/omnimarket/nodes/node_overlay_setting_set_effect/contract.yaml"
)
STORED_INSTALLS: list[dict[str, Any]] = [
    {"host": "example-a", "tool": "claude", "host_aliases": ["example-host.local"]},
    {"host": "example-b", "tool": "codex"},
]


def _empty_store(_overlay_id: str) -> dict[str, Any] | None:
    return None


def test_empty_store_starts_from_the_contract_defaults() -> None:
    settings = load_settings(reader=_empty_store)
    defaults = contract_defaults()
    assert settings.quiet_minutes == defaults["quiet_minutes"] == 30
    assert settings.lookback_minutes == defaults["lookback_minutes"] == 240
    assert settings.check_interval_seconds == defaults["check_interval_seconds"] == 300
    assert [k.kind for k in settings.required_kinds] == [
        "session_start",
        "tool_use",
        "stop",
    ]
    assert settings.installs == ()


def test_a_stored_value_wins_and_unset_keys_keep_the_default() -> None:
    asked: list[str] = []

    def store(overlay_id: str) -> dict[str, Any] | None:
        asked.append(overlay_id)
        return {"quiet_minutes": 45, "installs": STORED_INSTALLS}

    settings = load_settings(reader=store)
    assert asked == [NODE_NAME]
    assert settings.quiet_minutes == 45
    assert [(i.host, i.tool) for i in settings.installs] == [
        ("example-a", "claude"),
        ("example-b", "codex"),
    ]
    assert settings.installs[0].host_aliases == ("example-host.local",)
    assert settings.lookback_minutes == 240


def test_no_settings_file_is_read_or_shipped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    decoy = tmp_path / NODE_NAME
    decoy.mkdir()
    (decoy / "overlay.yaml").write_text("quiet_minutes: 999\n", encoding="utf-8")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))
    assert load_settings(reader=_empty_store).quiet_minutes == 30
    assert not (NODE_DIR / "overlay.example.yaml").exists()


def test_a_broken_stored_value_refuses_and_names_the_overlay() -> None:
    with pytest.raises(ValueError, match=NODE_NAME):
        load_settings(reader=lambda _id: {"quiet_minutes": 0})


def test_every_setting_is_declared_settable_for_the_node() -> None:
    contract = yaml.safe_load(SET_CONTRACT.read_text(encoding="utf-8"))
    keys = {
        s.key for s in load_settable_settings(contract) if s.overlay_id == NODE_NAME
    }
    assert keys == {
        "installs",
        "required_kinds",
        "lookback_minutes",
        "quiet_minutes",
        "check_interval_seconds",
    }


def test_the_handler_reads_the_store_on_every_request() -> None:
    quiet = {"value": 30}
    reads: list[int] = []

    def store(_id: str) -> dict[str, Any] | None:
        reads.append(quiet["value"])
        return {"quiet_minutes": quiet["value"], "check_interval_seconds": 1}

    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    handler = HandlerHookInstallSilenceAlert(
        settings_reader=store,
        clock=lambda: now,
        events_reader=_Empty(),
        ledger_reader=_Empty(),
        alarm=_Alarm(),
    )
    first = handler.handle(ModelHookInstallSilenceTrigger())
    quiet["value"] = 60
    handler.handle(ModelHookInstallSilenceTrigger())
    assert reads == [30, 60]
    # No install is declared in the store yet: nothing is judged and nothing alerts.
    assert first.outcome is EnumSilenceOutcome.QUIET
    assert "no install" in first.reason


class _Empty:
    def read(self, _since: datetime) -> tuple[()]:
        return ()


class _Alarm:
    def handle(
        self, _request: ModelLabAlarmDeliveryRequest
    ) -> ModelLabAlarmDeliveryResult:
        raise AssertionError("no alarm is delivered for an empty install list")
