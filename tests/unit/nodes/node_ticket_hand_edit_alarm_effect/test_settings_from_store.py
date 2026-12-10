# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hand-edit alarm reads each setting from the settings store; the contract's defaults fill what the store lacks (OMN-23776).

Ruling 2026-12-10T12:18:31Z: a settings file is allowed only as a bootstrap pointer or a declared default contract
parameter. The node keeps no settings file: the three values it needs to start are the contract's own defaults, and a value
an operator sets goes in the store with node_overlay_setting_set_effect.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.nodes.node_overlay_main_load_check_effect.handlers.handler_overlay_required_check import (
    overlay_requirement,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    load_settable_settings,
)
from omnimarket.nodes.node_ticket_hand_edit_alarm_effect.models import (
    EnumTicketHandEditOutcome,
)
from omnimarket.nodes.node_ticket_hand_edit_alarm_effect.overlay import (
    OVERLAY_ID,
    load_settings,
)
from tests.unit.nodes.node_ticket_hand_edit_alarm_effect.support import (
    make_rig,
    seeded_store,
)

NODES = Path(__file__).resolve().parents[4] / "src" / "omnimarket" / "nodes"
NODE_DIR = NODES / "node_ticket_hand_edit_alarm_effect"
KEYS = (
    "check_interval_seconds",
    "initial_lookback_seconds",
    "max_pages",
    "node_actor_id",
)


_store_holding = seeded_store


def test_empty_store_starts_from_contract_defaults() -> None:
    settings = load_settings(store=InMemoryOverlayStore())
    assert settings.check_interval_seconds == 60
    assert settings.initial_lookback_seconds == 3600
    assert settings.max_pages == 10
    assert settings.node_actor_id is None


def test_no_store_starts_from_contract_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ONEX_SETTINGS_STORE_KIND", raising=False)
    assert load_settings().check_interval_seconds == 60


def test_stored_value_is_read_and_the_rest_stay_default() -> None:
    settings = load_settings(store=_store_holding({"check_interval_seconds": 30}))
    assert settings.check_interval_seconds == 30
    assert settings.initial_lookback_seconds == 3600
    assert settings.max_pages == 10


def test_a_settings_file_is_not_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / OVERLAY_ID / "overlay.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump({"check_interval_seconds": 5}), encoding="utf-8")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))
    assert load_settings(store=InMemoryOverlayStore()).check_interval_seconds == 60


def test_invalid_stored_value_refuses() -> None:
    with pytest.raises(NodeOverlayError):
        load_settings(store=_store_holding({"check_interval_seconds": 0}))


def test_store_that_does_not_answer_refuses() -> None:
    class Down:
        async def read_current(self, overlay_id: str) -> None:
            raise ConnectionError("down")

    with pytest.raises(NodeOverlayError):
        load_settings(store=Down())  # type: ignore[arg-type]


def test_sweep_follows_the_stored_interval(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = make_rig(monkeypatch, tmp_path, settings={"check_interval_seconds": 600})
    assert rig.sweep().outcome is not EnumTicketHandEditOutcome.REFUSED
    assert rig.sweep().outcome is EnumTicketHandEditOutcome.THROTTLED


def test_node_keeps_no_settings_file_and_declares_each_key_settable() -> None:
    assert overlay_requirement(NODE_DIR) is None
    assert not (NODE_DIR / "overlay.example.yaml").exists()
    contract = yaml.safe_load(
        (NODES / "node_overlay_setting_set_effect" / "contract.yaml").read_text(
            encoding="utf-8"
        )
    )
    declared = {
        spec.key
        for spec in load_settable_settings(contract)
        if spec.overlay_id == OVERLAY_ID
    }
    assert declared == set(KEYS)
