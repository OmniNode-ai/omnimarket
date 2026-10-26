# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every replay uses synthetic overlays, never the operator's deployment."""

import json

import pytest

from tests.nodes.node_landing_placement_effect.overlay_fixture import write_overlay


@pytest.fixture(autouse=True)
def placement_overlay(tmp_path_factory, monkeypatch):
    tmp_path = tmp_path_factory.mktemp("placement-overlay")
    write_overlay(tmp_path)
    priority = tmp_path / "lane_priority_classes.json"
    priority.write_text(
        json.dumps(
            {
                "classes": ["mvp-landing", "process-fix", "other"],
                "repos": {},
                "tickets": {},
            }
        )
    )
    monkeypatch.setenv("ONEX_LANE_PRIORITY_CLASSES", str(priority))
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))
    monkeypatch.delenv("ONEX_LAB_RUN_HOSTS", raising=False)
    monkeypatch.delenv("ONEX_REGISTRY_ROOT", raising=False)
    monkeypatch.delenv("LANDING_POOL_HOSTS", raising=False)
