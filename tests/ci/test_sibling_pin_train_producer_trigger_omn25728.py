# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25728 AC2: sibling-pin-train.yml triggers on repository_dispatch producer-dev-tag."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

WORKFLOW = (
    Path(__file__).resolve().parents[2]
    / ".github"
    / "workflows"
    / "sibling-pin-train.yml"
)


def _triggers() -> dict[str, Any]:
    doc = yaml.safe_load(WORKFLOW.read_text())
    return doc.get(True) or doc.get("on") or {}


def test_train_triggers_on_repository_dispatch_producer_dev_tag() -> None:
    assert _triggers()["repository_dispatch"]["types"] == ["producer-dev-tag"]


def test_train_mints_no_pull_request_context() -> None:
    triggers = _triggers()
    assert "pull_request" not in triggers
    assert "pull_request_target" not in triggers
