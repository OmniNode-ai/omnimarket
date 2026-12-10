"""The hand-edit alarm's settings are default contract parameters, so no overlay is required (OMN-23776).

Ruling 2026-12-10T12:18:31Z: settings go in overlay files only when the overlay is for bootstrapping or the value is a
default contract parameter. The three values the paired overlay change carried are the node's own defaults, so they
live in contract.yaml and the node loads with no overlay document anywhere.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_overlay_main_load_check_effect.handlers.handler_overlay_required_check import (
    overlay_requirement,
)
from omnimarket.nodes.node_ticket_hand_edit_alarm_effect.models import (
    EnumTicketHandEditOutcome,
)
from omnimarket.nodes.node_ticket_hand_edit_alarm_effect.overlay import load_settings
from tests.unit.nodes.node_ticket_hand_edit_alarm_effect.support import make_rig

NODE_DIR = (
    Path(__file__).resolve().parents[4]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_ticket_hand_edit_alarm_effect"
)


@pytest.fixture
def no_overlay(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    empty = tmp_path / "no-overlay-root"
    empty.mkdir()
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(empty))
    monkeypatch.delenv("OMNI_HOME", raising=False)
    monkeypatch.delenv("OMNIBASE_PATH", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    return empty


def test_contract_declares_the_defaults() -> None:
    raw = yaml.safe_load((NODE_DIR / "contract.yaml").read_text(encoding="utf-8"))
    assert raw["settings_defaults"] == {
        "check_interval_seconds": 60,
        "initial_lookback_seconds": 3600,
        "max_pages": 10,
    }


def test_overlay_is_not_required_by_the_main_load_check() -> None:
    requirement = overlay_requirement(NODE_DIR)
    assert requirement is not None
    assert requirement.required is False


def test_settings_load_from_contract_defaults_with_no_overlay(no_overlay: Path) -> None:
    settings = load_settings()
    assert settings.check_interval_seconds == 60
    assert settings.initial_lookback_seconds == 3600
    assert settings.max_pages == 10
    assert settings.node_actor_id is None
    assert settings.normalizations == ()


def test_sweep_runs_with_no_overlay(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = make_rig(monkeypatch, tmp_path)
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "absent"))
    assert rig.sweep().outcome is not EnumTicketHandEditOutcome.REFUSED


def test_an_overlay_document_still_overrides_the_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    make_rig(monkeypatch, tmp_path, settings={"initial_lookback_seconds": 120})
    assert load_settings().initial_lookback_seconds == 120
    assert load_settings().check_interval_seconds == 60
