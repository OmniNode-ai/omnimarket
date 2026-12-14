# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The regression node runs on its contract-declared defaults and its overlay is an override (OMN-26619).

A hosted runner's overlay load check refused the node because the overlay tree held no document for it. The node's defaults are
declared in the package, so the overlay is optional: with none served the node reads the defaults, with one served the overlay
replaces them.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_delegation_check_transition_effect.overlay import (
    load_settings,
)
from omnimarket.nodes.node_overlay_main_load_check_effect.handlers.handler_overlay_required_check import (
    overlay_requirement,
)

pytestmark = pytest.mark.unit

NODE = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_delegation_check_transition_effect"
)
WATCHED = ("C11", "C12", "C15", "C16", "C28")
OVERLAY_FILE_ENV = "ONEX_DELEGATION_CHECK_REGRESSION_OVERLAY"


def test_the_overlay_is_declared_optional() -> None:
    requirement = overlay_requirement(NODE)
    assert requirement is not None
    assert requirement.required is False


def test_with_no_overlay_served_the_node_reads_its_declared_defaults(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv(OVERLAY_FILE_ENV, raising=False)
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))
    settings = load_settings()
    assert tuple(c.check_id for c in settings.checks) == WATCHED
    assert settings.max_alarm_latency_seconds == 900
    assert settings.flap_alarm_count == 2
    assert settings.registry_root is None


def test_a_served_overlay_replaces_the_defaults(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    document = yaml.safe_load((NODE / "overlay.defaults.yaml").read_text("utf-8"))
    document["owner"] = "override-owner"
    document["checks"] = document["checks"][:2]
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text(yaml.safe_dump(document), encoding="utf-8")
    monkeypatch.setenv(OVERLAY_FILE_ENV, str(overlay))
    settings = load_settings()
    assert settings.owner == "override-owner"
    assert len(settings.checks) == 2


def test_a_broken_served_overlay_does_not_fall_back_to_the_defaults(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text("owner: ''\n", encoding="utf-8")
    monkeypatch.setenv(OVERLAY_FILE_ENV, str(overlay))
    with pytest.raises(Exception, match="node_delegation_check_transition_effect"):
        load_settings()
